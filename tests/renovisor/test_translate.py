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
from typing import Any, Dict, Mapping, Optional

import pytest

from hisim.components.generic_boiler import BoilerType, GenericBoilerConfig
from hisim.energy_system.loader import load_energy_system
from hisim.renovisor.apply import SelectsNothing, apply
from hisim.renovisor.constants import BuildingDefaults, DesignTemperatures, RoofDefaults, StorageDefaults
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import RealizedTwin
from hisim.renovisor.layers import SimulatedEnvelope
from hisim.renovisor.report import MappingReport
from hisim.renovisor.request import Request, RequestError, SemanticChecks
from hisim.renovisor.translate import BaseFiles, Targets, TranslatedSystem, Translator
from hisim.renovisor.vocabulary import HeatGenerator, ReportStatus, ThermalElement
from hisim.renovisor.whitelist import Whitelist

BASE_FILES = Path(__file__).resolve().parents[2] / "energy_systems"

#: The generators a request may name and HiSim simulates: all but the refused ones (solid fuel).
SIMULATED_GENERATORS = [
    generator for generator in HeatGenerator if generator not in SemanticChecks.UNSUPPORTED_GENERATORS
]


def translate(document: Mapping[str, Any]) -> TranslatedSystem:
    """Validate, apply and translate one request document."""
    whitelist = Whitelist.load()
    request = Request.parse(copy.deepcopy(dict(document)))
    applied = apply(request, request.measures, whitelist)
    return Translator(BASE_FILES, whitelist).translate(request, applied)


def baseline(**house: Any) -> Dict[str, Any]:
    """Return the mockup with an empty package and the given house paths overwritten."""
    document = copy.deepcopy(ContractFiles.request_mockup())
    document["measures"] = []
    for path, value in house.items():
        node: Any = document["house"]
        parts = path.split("__")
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
    """Sixteen simulated generators, eight base twins, and a file that loads for every one of them."""

    @pytest.mark.parametrize("generator", SIMULATED_GENERATORS)
    def test_the_file_loads_back_and_names_the_twins_generator(self, generator: HeatGenerator) -> None:
        """The self-check of §5.1 step 3, and the generator entry of §5.2."""
        system = translate(baseline(heating__type_of_system=generator.value))

        assert load_energy_system(system.yaml_text) is not None
        assert system.base_file_name == BaseFiles.select(generator, with_solar_thermal=False)
        assert _entry(system, BaseFiles.generator_component(system.base_file_name)) is not None

    @pytest.mark.parametrize("generator", SIMULATED_GENERATORS)
    def test_the_file_carries_no_placeholder_and_changes_nothing_forbidden(
        self, generator: HeatGenerator
    ) -> None:
        """The diff rule runs inside ``translate``; this is the claim it makes, written down."""
        system = translate(baseline(heating__type_of_system=generator.value))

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
        system = translate(baseline(heating__type_of_system=generator.value))

        config = config_of(system, BaseFiles.generator_component(system.base_file_name))
        assert config.get(Targets.BOILER_TYPE) == boiler_type

    @pytest.mark.parametrize("generator", HeatGenerator.boilers())
    def test_the_request_checks_boiler_table_is_the_translated_twins(self, generator: HeatGenerator) -> None:
        """``SemanticChecks.BOILER_FUEL_AND_TYPE`` names the fuel and type the twin's boiler gets.

        The request check needs them before anything is translated, to refuse a stated seasonal efficiency above
        the boiler's own ceiling; read off the twin's preset and the re-typing, they must agree.
        """
        system = translate(baseline(heating__type_of_system=generator.value))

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
        system = translate(baseline(heating__type_of_system=generator.value))

        has_water_circuit = _entry(system, Targets.HEAT_DISTRIBUTION_CONTROLLER) is not None
        assert has_water_circuit is (generator not in SemanticChecks.GENERATORS_WITHOUT_WATER_CIRCUIT)

    def test_a_solar_thermal_house_runs_the_twin_that_wires_a_collector(self) -> None:
        """Only gas and the heat pump have one, which is why the others are on the list."""
        system = translate(
            baseline(
                heating__type_of_system="condensing_gas_heating",
                solar_thermal_system={"supplies": "dhw_only"},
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
        document["location"]["country"] = country
        document["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}]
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
        """Five elements, five config fields, each written verbatim from the request."""
        system = translate(baseline())

        config = config_of(system, Targets.BUILDING)
        assert config["facade_u_value_in_watt_per_m2_per_kelvin"] == 1.78
        assert config["roof_u_value_in_watt_per_m2_per_kelvin"] == 0.4
        assert config["floor_u_value_in_watt_per_m2_per_kelvin"] == 0.7
        assert config["window_u_value_in_watt_per_m2_per_kelvin"] == 3.7
        assert config["door_u_value_in_watt_per_m2_per_kelvin"] == 3.0

    def test_a_stated_area_pins_the_element_and_an_absent_one_does_not(self) -> None:
        """An absent area keeps the archetype's own, scaled to the conditioned floor area."""
        system = translate(baseline(building__facade={"u_value_in_watt_per_m2_per_kelvin": 1.1, "area_in_m2": 173}))

        config = config_of(system, Targets.BUILDING)
        assert config["facade_area_in_m2"] == 173
        assert "roof_area_in_m2" not in config

    def test_the_emitters_reach_the_heat_distribution_controller(self) -> None:
        """The request's word becomes the HiSim member's name, which the controller reads."""
        system = translate(baseline(heat_distribution={"type_of_system": "surface_heating"}))

        assert config_of(system, Targets.HEAT_DISTRIBUTION_CONTROLLER)[Targets.HEATING_SYSTEM] == "FLOORHEATING"

    def test_a_stated_room_set_point_reaches_the_building(self) -> None:
        """It propagates to the heat distribution controller as a fact, which is why it is written."""
        system = translate(baseline(building__set_heating_temperature_in_celsius=23))

        assert config_of(system, Targets.BUILDING)[Targets.SET_HEATING_TEMPERATURE] == 23

    def test_a_kept_heat_pumps_rated_scop_reaches_hplib(self) -> None:
        """hisim-component-physics-4g9.15: both ratings land on the hplib config, which calibrates its fit to them."""
        system = translate(
            baseline(
                heating={
                    "type_of_system": "air_source_heat_pump",
                    "heatpump_scop_en14825_w35": 4.6,
                    "heatpump_scop_en14825_w55": 3.4,
                }
            )
        )
        component = BaseFiles.generator_component(system.base_file_name)
        config = config_of(system, component)

        assert config[Targets.STANDARDIZED_SCOP_W35] == 4.6
        assert config[Targets.STANDARDIZED_SCOP_W55] == 3.4
        line = system.report.line("house.heating.heatpump_scop_en14825_w55")
        assert line is not None and line.status is ReportStatus.USED

    def test_a_replaced_heat_pumps_rating_does_not_reach_the_new_one(self) -> None:
        """The SCOP rated the old unit; the heating_system measure's new pump keeps hplib's fit."""
        document = baseline(heating={"type_of_system": "air_source_heat_pump", "heatpump_scop_en14825_w55": 3.4})
        document["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}]
        system = translate(document)
        component = BaseFiles.generator_component(system.base_file_name)

        assert config_of(system, component).get(Targets.STANDARDIZED_SCOP_W55) is None
        line = system.report.line("house.heating.heatpump_scop_en14825_w55")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note is not None and "the new heat pump keeps hplib's generic fit" in line.note

    def test_a_heat_pump_replaced_by_a_boiler_leaves_no_fit_to_keep(self) -> None:
        """The removed rating's note says the new generator is not a heat pump, not that it keeps a fit."""
        document = baseline(heating={"type_of_system": "air_source_heat_pump", "heatpump_scop_en14825_w35": 4.6})
        document["measures"] = [{"id": "heating_system", "options": {"type_of_system": "condensing_gas_heating"}}]
        system = translate(document)

        line = system.report.line("house.heating.heatpump_scop_en14825_w35")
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
                heating={
                    "type_of_system": generator,
                    "heatpump_scop_en14825_w35": 5.0,
                    "heatpump_scop_en14825_w55": 3.8,
                }
            )
        )
        component = BaseFiles.generator_component(system.base_file_name)

        assert config_of(system, component)[Targets.STANDARDIZED_SCOP_W35] == 5.0
        for request_key in ("heatpump_scop_en14825_w35", "heatpump_scop_en14825_w55"):
            line = system.report.line(f"house.heating.{request_key}")
            assert line is not None and line.status is ReportStatus.APPROXIMATED
            assert line.note is not None and "calibrates hplib's air/water model" in line.note and note in line.note

    def test_a_tank_insulation_measure_halves_the_storages_loss(self) -> None:
        """Half the class default, which is an approximation standing in for the pipes too."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["measures"] = [{"id": "hot_water_tank_and_pipe_insulation"}]

        system = translate(document)

        config = config_of(system, Targets.DHW_STORAGE)
        assert config[Targets.STORAGE_HEAT_TRANSFER] == StorageDefaults.TANK_INSULATED_HEAT_TRANSFER


@pytest.mark.base
class TestTheSwitchesOfDecisionDD:
    """No ``pv`` group and no third EMS option: the twins as they stand, and what that means."""

    def test_a_house_without_photovoltaics_pins_the_array_to_zero(self) -> None:
        """No twin has a pv group, so absence is a zero-power array rather than a missing one."""
        system = translate(baseline(pv_system=None))

        assert config_of(system, Targets.PV)[Targets.POWER_IN_WATT] == 0
        line = system.report.line("house.pv_system")
        assert line is not None and line.status is ReportStatus.DEFAULTED

    def test_a_share_of_the_roof_leaves_the_power_to_hisim(self) -> None:
        """The array then moves with the roof, which is what the share is for."""
        system = translate(baseline(pv_system={"size_in_percent_of_roof_area": 60}))

        config = config_of(system, Targets.PV)
        assert config[Targets.SHARE_OF_ROOF] == pytest.approx(0.6)
        assert Targets.POWER_IN_WATT not in config

    def test_the_array_is_oriented_from_the_roof_when_the_request_says_nothing(self) -> None:
        """A pitched roof is 30 degrees and due south, both reported as defaults."""
        system = translate(baseline(pv_system={"size_in_percent_of_roof_area": 60}))

        config = config_of(system, Targets.PV)
        assert config[Targets.AZIMUTH] == RoofDefaults.AZIMUTH
        assert config[Targets.TILT] == RoofDefaults.TILT_BY_ROOF_SHAPE["pitched"]

    def test_a_house_without_a_battery_is_metered_directly(self) -> None:
        """The fix of c02bc801: the twins' default battery sizes itself from a zero-power array."""
        system = translate(baseline(battery=None))

        assert system.model.variants[Targets.ELECTRICITY_MANAGEMENT].selected == Targets.METERED_DIRECTLY

    def test_a_house_with_a_battery_selects_the_energy_management_system(self) -> None:
        """Capacity and inverter are pinned together, because the class's C-rate ties them."""
        system = translate(baseline(battery={"custom_battery_capacity_generic_in_kilowatt_hour": 8}))

        assert system.model.variants[Targets.ELECTRICITY_MANAGEMENT].selected == Targets.WITH_BATTERY
        config = config_of(system, Targets.BATTERY)
        assert config[Targets.BATTERY_CAPACITY] == 8
        assert config[Targets.BATTERY_INVERTER] == pytest.approx(8 * 500.0)

    def test_a_battery_measures_stated_power_pins_the_inverter(self) -> None:
        """Contract 882a8c1: capacity and power map straight onto the two Battery fields."""
        document = baseline()
        document["measures"] = [{"id": "battery_system", "options": {"capacity_in_kwh": 10, "power_in_watt": 4000}}]
        system = translate(document)

        assert system.model.variants[Targets.ELECTRICITY_MANAGEMENT].selected == Targets.WITH_BATTERY
        config = config_of(system, Targets.BATTERY)
        assert config[Targets.BATTERY_CAPACITY] == 10
        assert config[Targets.BATTERY_INVERTER] == 4000
        assert system.report.line("house.battery.power_in_watt") is None

    def test_a_pv_measure_sizes_the_array_by_its_roof_share_and_keeps_the_orientation(self) -> None:
        """Contract 12da9bb moved the array's power and orientation into ``arrays``, which no request can carry yet.

        The measure's roof share sizes the array, as it did when no power was stated, and the
        house's azimuth and tilt stay.
        """
        document = baseline(pv_system={"power_in_watt": 3000, "azimuth": 170, "tilt": 35})
        document["measures"] = [{"id": "photovoltaic_system", "options": {"size_in_percent_of_roof_area": 60}}]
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
    The heat pump's thermal power has no field in the request contract, so a request cannot
    state it: the schema refuses the key, and nothing is dropped silently.
    """

    def test_a_battery_measures_capacity_and_power_reach_the_configured_battery_unchanged(self) -> None:
        """The values survive group expansion and the sizing kernel, the stages after the translator."""
        document = baseline()
        document["measures"] = [{"id": "battery_system", "options": {"capacity_in_kwh": 15, "power_in_watt": 6000}}]
        system = translate(document)

        configured = {name: config for name, _, config in RealizedTwin.of(system.model).components}
        battery = configured[Targets.BATTERY]
        assert battery.custom_battery_capacity_generic_in_kilowatt_hour == 15
        assert battery.custom_pv_inverter_power_generic_in_watt == 6000

    @pytest.mark.parametrize("key", ["thermal_power_in_watt", "set_thermal_output_power_in_watt", "power_in_watt"])
    def test_a_heat_pump_power_in_the_house_is_refused_rather_than_dropped(self, key: str) -> None:
        """The contract has no heat-pump size; stating one is a request error, not a silent auto-size."""
        with pytest.raises(RequestError) as caught:
            translate(baseline(heating__type_of_system="air_source_heat_pump", **{f"heating__{key}": 8000}))

        assert [problem.code.value for problem in caught.value.problems] == ["key.unknown"]


@pytest.mark.base
class TestTheHouseFieldsOfTheSharedSchemaAt882a8c1:
    """hisim-wevr: the battery's power, the array's power beside its share, its loss, the air conditioner's year."""

    def test_a_house_batterys_stated_power_pins_the_inverter(self) -> None:
        """house.battery.power_in_watt lands on custom_pv_inverter_power_generic_in_watt, reported used."""
        system = translate(
            baseline(battery={"custom_battery_capacity_generic_in_kilowatt_hour": 8, "power_in_watt": 3000})
        )

        config = config_of(system, Targets.BATTERY)
        assert config[Targets.BATTERY_CAPACITY] == 8
        assert config[Targets.BATTERY_INVERTER] == 3000
        line = system.report.line("house.battery.power_in_watt")
        assert line is not None and line.status is ReportStatus.USED and line.value == 3000

    def test_a_house_battery_without_a_power_is_half_a_c_reported_as_a_default(self) -> None:
        """Absent: 0.5 C of the capacity, the catalogue's rule and the class's own (§5 defaults)."""
        system = translate(baseline(battery={"custom_battery_capacity_generic_in_kilowatt_hour": 8}))

        line = system.report.line("house.battery.power_in_watt")
        assert line is not None and line.status is ReportStatus.DEFAULTED
        assert line.value == pytest.approx(8 * 500.0)

    def test_a_legacy_days_to_cover_battery_takes_a_stated_power(self) -> None:
        """The power sits beside either sizing; the days still size the capacity."""
        system = translate(baseline(battery={"days_to_cover": 2, "power_in_watt": 2500}))

        assert config_of(system, Targets.BATTERY)[Targets.BATTERY_INVERTER] == 2500
        days = system.report.line("house.battery.days_to_cover")
        assert days is not None and days.status is ReportStatus.APPROXIMATED

    def test_a_house_array_with_power_and_share_is_sized_by_the_power(self) -> None:
        """§3.13: both may be given; the power sizes the array and the share is recorded, as for the measure."""
        system = translate(baseline(pv_system={"power_in_watt": 4200, "size_in_percent_of_roof_area": 60}))

        config = config_of(system, Targets.PV)
        assert config[Targets.POWER_IN_WATT] == 4200
        assert config[Targets.SHARE_OF_ROOF] == pytest.approx(0.6)
        share = system.report.line("house.pv_system.size_in_percent_of_roof_area")
        assert share is not None and "power_in_watt sizes the array" in (share.note or "")
        power = system.report.line("house.pv_system.power_in_watt")
        assert power is not None and power.status is ReportStatus.USED

    def test_a_house_arrays_shading_loss_is_not_implemented_at_its_path(self) -> None:
        """The array model has no shading loss; the leaf carries the list's sentence."""
        system = translate(baseline(pv_system={"size_in_percent_of_roof_area": 60, "shading_losses_in_percent": 5}))

        line = system.report.line("house.pv_system.shading_losses_in_percent")
        assert line is not None and line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "unshaded" in (line.note or "")

    def test_the_air_conditioners_installation_year_is_accounted_for_with_the_block(self) -> None:
        """The whole block is not_implemented_yet; the new leaf gets the block's sentence, not a translator error."""
        document = baseline(air_conditioning={"power_in_watt": 3000, "installation_year": 2012})
        system = translate(document)

        system.report.assert_complete(document)
        for name in ("power_in_watt", "installation_year"):
            line = system.report.line(f"house.air_conditioning.{name}")
            assert line is not None and line.status is ReportStatus.NOT_IMPLEMENTED_YET, name

    @pytest.mark.parametrize(
        "block, measure, superseded",
        [
            ("pv_system", {"id": "photovoltaic_system", "options": {"size_in_percent_of_roof_area": 50}},
             {"power_in_watt": 3000}),
            ("battery", {"id": "battery_system", "options": {"capacity_in_kwh": 10}},
             {"days_to_cover": 2, "power_in_watt": 2000}),
        ],
    )
    def test_a_value_of_the_device_a_measure_replaces_is_reported_rather_than_a_translator_error(
        self, block: str, measure: Dict[str, Any], superseded: Dict[str, Any]
    ) -> None:
        """The measure describes the new device (§4.2); the old one's sizing has nothing left to size."""
        document = baseline(**{block: dict(superseded)})
        document["measures"] = [measure]
        system = translate(document)

        system.report.assert_complete(document)
        for name in superseded:
            line = system.report.line(f"house.{block}.{name}")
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

    CASES = [
        ({"ventilation": {"type_of_system": "natural"}}, "house.ventilation.type_of_system",
         {"ventilation": {"type_of_system": "mechanical_extract"}}),
        ({"ventilation": {"air_tightness": "as_built"}}, "house.ventilation.air_tightness",
         {"ventilation": {"air_tightness": "diy_sealed"}}),
        ({"temperature_control": {"type_of_system": "traditional_thermostats"}},
         "house.temperature_control.type_of_system",
         {"temperature_control": {"type_of_system": "smart_heating_control_system"}}),
        ({"hot_water": {"supply": "together_with_heating_system"}}, "house.hot_water.supply",
         {"hot_water": {"supply": "separate_direct_electric"}}),
        ({"solar_thermal_system": {"supplies": "dhw_only"}}, "house.solar_thermal_system.supplies",
         {"solar_thermal_system": {"supplies": "dhw_and_space_heating"}}),
        ({"solar_thermal_system": {"supplies": "dhw_only", "collector_type": "flat_plate"}},
         "house.solar_thermal_system.collector_type",
         {"solar_thermal_system": {"supplies": "dhw_only", "collector_type": "evacuated_tube"}}),
    ]

    @pytest.mark.parametrize("house, path, listed", CASES, ids=[case[1] for case in CASES])
    def test_the_agreeing_value_is_approximated_and_the_file_does_not_move(
        self, house: Dict[str, Any], path: str, listed: Dict[str, Any]
    ) -> None:
        """The agreeing value and a listed one translate to the same energy system."""
        agreeing = translate(baseline(**house))
        other = translate(baseline(**listed))

        line = agreeing.report.line(path)
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert "selects nothing" in (line.note or "")
        assert "modelled as" not in (line.note or "")
        other_line = other.report.line(path)
        assert other_line is not None and other_line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert agreeing.model.components == other.model.components

    def test_a_separate_heat_pump_on_a_heat_pump_house_is_the_space_heating_one(self) -> None:
        """The heat pump makes the hot water too, which stands in for a separate one."""
        system = translate(
            baseline(heating__type_of_system="air_source_heat_pump", hot_water={"supply": "separate_heat_pump"})
        )

        line = system.report.line("house.hot_water.supply")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note == SelectsNothing.HOT_WATER_SEPARATE_HEAT_PUMP

    def test_a_supply_the_plan_removed_explains_the_new_system_not_the_old(self) -> None:
        """A planned type with no supply value replaces the stated supply; the line says so.

        Example: the air-source heat-pump house with a ``separate_heat_pump`` installs a
        ``gas_storage_water_heater``. The line no longer explains the removed heat pump, and the
        energy system is the one the house with no supply at all runs.
        """
        document = baseline(heating__type_of_system="air_source_heat_pump", hot_water={"supply": "separate_heat_pump"})
        document["measures"] = [{"id": "hot_water_system", "options": {"type_of_system": "gas_storage_water_heater"}}]

        system = translate(document)

        line = system.report.line("house.hot_water.supply")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note is not None and line.note.startswith("the hot_water_system measure replaced the system")
        assert line.value is None
        unstated = translate(baseline(heating__type_of_system="air_source_heat_pump"))
        assert system.model.components == unstated.model.components


@pytest.mark.base
class TestTheEmitterOnDirectElectricHeating:
    """hisim-vdbp: the schema requires an emitter, which direct electric heating has no water circuit for."""

    NOTE = "The emitter is not used because direct electric heating has no water circuit."

    @pytest.mark.parametrize("emitter", ["surface_heating", "low_temperature_radiator", "conventional_radiator"])
    def test_every_emitter_is_reported_as_not_used(self, emitter: str) -> None:
        """Including the low-temperature radiator, whose surface-heating substitution does not apply here."""
        document = baseline(
            heating={"type_of_system": "electric_heating"}, heat_distribution={"type_of_system": emitter}
        )
        system = translate(document)

        system.report.assert_complete(document)
        line = system.report.line("house.heat_distribution.type_of_system")
        assert line is not None
        assert (line.status, line.value, line.note) == (ReportStatus.NOT_IMPLEMENTED_YET, emitter, self.NOTE)
        assert not config_of(system, Targets.HEAT_DISTRIBUTION_CONTROLLER)

    @pytest.mark.parametrize(
        "emitter, member", [("surface_heating", "FLOORHEATING"), ("conventional_radiator", "RADIATOR")]
    )
    def test_a_heat_pump_still_uses_it(self, emitter: str, member: str) -> None:
        """A generator with a water circuit is unchanged."""
        system = translate(
            baseline(heating={"type_of_system": "air_source_heat_pump"}, heat_distribution={"type_of_system": emitter})
        )

        line = system.report.line("house.heat_distribution.type_of_system")
        assert line is not None and (line.status, line.value) == (ReportStatus.USED, member)


def issue_72_request(generator: str, **building: Any) -> Dict[str, Any]:
    """Return a baseline the production frontend sent (renovisorissues #72), with its 90 % default."""
    return {
        "schema_version": 1,
        "location": {"country": "IE"},
        "house": {
            "building": {
                "building_type": "detached_sfh",
                "construction_year": 1985,
                "absolute_conditioned_floor_area_in_m2": 300,
                "living_area_in_m2": 300,
                "number_of_storeys": 2,
                "set_heating_temperature_in_celsius": 21,
                "retrofit_status": "usual_refurb",
                "roof": {},
                "facade": {},
                "floor": {},
                "window": {},
                "door": {},
                **building,
            },
            "occupancy": {"number_of_residents": 5, "home_office_days_per_week": 0},
            "heating": {
                "type_of_system": generator,
                "cooking_range": False,
                "flow_temperature_in_celsius": 55,
                "seasonal_efficiency_in_percent": 90,
            },
            "heat_distribution": {"type_of_system": "conventional_radiator"},
            "temperature_control": {"type_of_system": "traditional_thermostats"},
        },
        "applicant": {"receives_means_tested_benefit": False, "managed_full_retrofit": True, "main_residence": False},
        "measures": [],
    }


@pytest.mark.base
class TestASeasonalEfficiencyWithoutABoiler:
    """renovisorissues #72: a generator with no efficiency parameter lists the stated figure instead of failing."""

    PATH = "house.heating.seasonal_efficiency_in_percent"

    @pytest.mark.parametrize(
        "document",
        [
            issue_72_request("district_heating"),
            issue_72_request(
                "electric_heating",
                building_type="terraced_sfh",
                construction_year=1900,
                absolute_conditioned_floor_area_in_m2=50,
                living_area_in_m2=50,
                retrofit_status="unrenovated",
                set_heating_temperature_in_celsius=18,
            ),
        ],
        ids=["district_heating", "electric_heating"],
    )
    def test_the_production_requests_translate_and_name_the_field(self, document: Dict[str, Any]) -> None:
        """Both bodies of the issue, verbatim in what matters: exit 0 and a note, not exit 3."""
        system = translate(document)

        system.report.assert_complete(document)
        line = system.report.line(self.PATH)
        assert line is not None
        assert (line.status, line.value) == (ReportStatus.NOT_IMPLEMENTED_YET, 90.0)
        assert line.note and "no efficiency parameter" in line.note

    @pytest.mark.parametrize("generator", [generator.value for generator in HeatGenerator.heat_pumps()])
    def test_every_heat_pump_lists_it(self, generator: str) -> None:
        """Ground-source and hybrid units follow the same hplib curve as the air-source one."""
        system = translate(issue_72_request(generator))

        line = system.report.line(self.PATH)
        assert line is not None
        assert (line.status, line.note) == (
            ReportStatus.NOT_IMPLEMENTED_YET, "The heat pump follows its hplib model curve."
        )

    def test_a_boiler_takes_it_as_its_ecodesign_seasonal_efficiency(self) -> None:
        """hisim-component-physics-4g9.66: the figure is eta_s (GCV) and scales the boiler's sourced curve.

        The old mapping wrote it as the full-load efficiency and 0.3 below it as the part-load one.
        """
        system = translate(issue_72_request("conventional_oil_heating"))

        line = system.report.line(self.PATH)
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note is not None and "scales the boiler type's sourced part-load curve" in line.note
        config = config_of(system, BaseFiles.generator_component(system.base_file_name))
        assert config[Targets.SEASONAL_EFFICIENCY] == pytest.approx(0.9)
        assert "eff_th_max" not in config and "eff_th_min" not in config


@pytest.mark.base
class TestTheBoilersInstallationYear:
    """hisim-component-physics-4g9.66: the existing boiler's year picks its efficiency row; a new boiler is current."""

    PATH = "house.heating.installation_year"

    def test_the_existing_boilers_year_reaches_the_boiler_and_its_line_says_so(self) -> None:
        """The mockup's gas boiler of 1995, kept, takes the 1990s row; the line stays the economics stage's."""
        system = translate(baseline(heating__installation_year=1995))

        config = config_of(system, BaseFiles.generator_component(system.base_file_name))
        assert config[Targets.INSTALLATION_YEAR] == 1995
        line = system.report.line(self.PATH)
        assert line is not None and line.status is ReportStatus.USED
        assert line.target == Translator.ECONOMICS_TARGET
        assert line.note is not None and "efficiency row" in line.note

    @pytest.mark.parametrize("generator", ["pellet_heating", "biomass_heating", "woodchip_heating"])
    def test_a_wood_boilers_line_says_the_year_does_not_change_its_efficiency(self, generator: str) -> None:
        """A pellet or wood-chip boiler takes its product data whatever the year; no IWU decade row is claimed."""
        system = translate(baseline(heating__type_of_system=generator, heating__installation_year=1995))

        line = system.report.line(self.PATH)
        assert line is not None and line.note is not None
        assert "whatever the year" in line.note and "IWU" not in line.note

    def test_a_replaced_boiler_leaves_no_year_on_the_new_one(self) -> None:
        """A heating_system measure that installs a condensing gas boiler makes it a current boiler."""
        document = baseline(heating__installation_year=1995)
        document["measures"] = [{"id": "heating_system", "options": {"type_of_system": "condensing_gas_heating"}}]
        system = translate(document)

        assert system.base_file_name == BaseFiles.select(HeatGenerator.CONDENSING_GAS_HEATING, with_solar_thermal=False)
        component = BaseFiles.generator_component(system.base_file_name)
        assert _entry(system, component) is not None  # the boiler is there
        assert Targets.INSTALLATION_YEAR not in config_of(system, component)


@pytest.mark.base
class TestSolidFuel:
    """renovisorissues #76 point 1: peat and coal are refused until HiSim has their carrier; logs are pellets."""

    def test_solid_fuel_is_refused_before_anything_is_translated(self) -> None:
        """No twin, no register row: the request validation names it."""
        with pytest.raises(RequestError) as caught:
            translate(baseline(heating__type_of_system="solid_fuel_heating"))

        assert [problem.code.value for problem in caught.value.problems] == ["heating.type_of_system.unsupported"]
        assert HeatGenerator.SOLID_FUEL_HEATING not in BaseFiles.BY_GENERATOR
        assert HeatGenerator.SOLID_FUEL_HEATING not in BaseFiles.BOILERS

    def test_logs_say_they_are_priced_and_emitted_as_pellets(self) -> None:
        """biomass_heating keeps the pellet twin, and its note says what that means for cost and CO2."""
        system = translate(baseline(heating__type_of_system="biomass_heating"))

        assert system.base_file_name == BaseFiles.select(HeatGenerator.PELLET_HEATING, with_solar_thermal=False)
        line = system.report.line("house.heating.type_of_system")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note is not None and "priced and their CO2 counted as wood pellets" in line.note


@pytest.mark.base
class TestElectricHeating:
    """Electric heating is a direct-acting heater at the all-day rate, and its line says so (renovisorissues #100)."""

    def test_the_house_line_is_approximated_with_the_tariff_sentence(self) -> None:
        """The electric-heating twin runs, and the generator's line names what it does not model."""
        system = translate(baseline(heating__type_of_system="electric_heating"))

        assert system.base_file_name == BaseFiles.select(HeatGenerator.ELECTRIC_HEATING, with_solar_thermal=False)
        line = system.report.line("house.heating.type_of_system")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note == "direct-acting electric heating at the all-day rate; night-storage heaters are not modelled"


@pytest.mark.base
class TestHydrogenHeating:
    """Hydrogen is counted at 0 kg CO2 per kWh, and its line says green hydrogen is assumed (renovisorissues #91)."""

    def test_the_house_line_is_used_with_the_green_hydrogen_sentence(self) -> None:
        """The hydrogen-boiler twin runs as asked, so the line stays used and carries the assumption."""
        system = translate(baseline(heating__type_of_system="hydrogen_heating"))

        assert system.base_file_name == BaseFiles.select(HeatGenerator.HYDROGEN_HEATING, with_solar_thermal=False)
        line = system.report.line("house.heating.type_of_system")
        assert line is not None and line.status is ReportStatus.USED
        assert line.note == "green hydrogen assumed: 0 kg CO2 per kWh"

    def test_a_gas_boiler_line_carries_no_assumption(self) -> None:
        """The sentence is hydrogen's alone: the mockup's gas boiler keeps a used line with no note."""
        system = translate(baseline())

        line = system.report.line("house.heating.type_of_system")
        assert line is not None and line.status is ReportStatus.USED
        assert line.note is None


#: The five elements, by their request names.
ELEMENTS = tuple(element.value for element in ThermalElement)

#: The U-value config field of each element on the ``Building``.
U_FIELDS = {element: f"{element}_u_value_in_watt_per_m2_per_kelvin" for element in ELEMENTS}


def undescribed(**house: Any) -> Dict[str, Any]:
    """Return the mockup's baseline with every element U-value removed and the given paths set.

    The Irish detached house of 1975 whose household knows nothing about its walls: the case
    ``retrofit_status`` exists for (calculation-request §3.4).
    """
    document = baseline(**house)
    for element in ELEMENTS:
        document["house"]["building"][element].pop("u_value_in_watt_per_m2_per_kelvin", None)
    return document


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
    """``building.retrofit_status`` selects the TABULA variant, a whole row (§3.4, §5.3, !24 and !25)."""

    STATES = ("unrenovated", "usual_refurb", "advanced_refurb")

    def test_three_states_give_three_envelopes_that_fall_from_unrenovated_to_advanced(self) -> None:
        """The spec's done-when: the translated Building points at the variant, and its U-values fall."""
        systems = [translate(undescribed(building__retrofit_status=state)) for state in self.STATES]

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
        system = translate(undescribed(building__retrofit_status=state))
        building = realized_building(system)

        for element in ELEMENTS:
            line = system.report.line(f"house.building.{element}.u_value_in_watt_per_m2_per_kelvin")
            assert line is not None and line.status is ReportStatus.DEFAULTED, element
            assert line.value == pytest.approx(getattr(building, U_FIELDS[element])), element
            assert f"IE.N.SFH.05.Gen.ReEx.001.{variant}" in str(line.note), element

    def test_an_undescribed_door_reports_the_estimated_door_not_the_rows_zero(self) -> None:
        """``IE.N.SFH.05`` states a door U-value of 0; the Building's estimate is what is reported."""
        system = translate(undescribed())

        line = system.report.line("house.building.door.u_value_in_watt_per_m2_per_kelvin")
        assert line is not None and line.status is ReportStatus.DEFAULTED
        assert line.value > 0
        assert line.value == pytest.approx(realized_building(system).door_u_value_in_watt_per_m2_per_kelvin)
        assert "mean U_Actual_Door_1" in str(line.note)

    def test_stated_u_values_override_the_variant_but_the_row_still_changes_the_house(self) -> None:
        """Every U-value stated: the config carries them whatever the variant, and the code and the air change."""
        unrenovated = translate(baseline())
        advanced = translate(baseline(building__retrofit_status="advanced_refurb"))

        assert constructor_of(advanced, Targets.BUILDING)["building_code"].endswith(".003")  # type: ignore[index]
        for element in ELEMENTS:
            field = U_FIELDS[element]
            assert config_of(advanced, Targets.BUILDING)[field] == config_of(unrenovated, Targets.BUILDING)[field]
        line = advanced.report.line("house.building.retrofit_status")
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
        line = translate(baseline()).report.line("house.building.retrofit_status")

        assert line is not None and line.status is ReportStatus.DEFAULTED
        assert line.value == "unrenovated"
        assert "variant 001" in str(line.note)
        assert "air infiltration 0.4 1/h" in str(line.note)
        assert "thermal-bridge surcharge 0.15 W/(m2K)" in str(line.note)

    def test_an_absent_status_keeps_the_codes_own_variant(self) -> None:
        """An expert code without a status: its own variant stands, and the line says so."""
        system = translate(baseline(building__tabula_building_code="IE.N.SFH.05.Gen.ReEx.001.002"))

        line = system.report.line("house.building.retrofit_status")
        assert line is not None and line.status is ReportStatus.DEFAULTED
        assert line.value == "usual_refurb"
        assert "own variant 002" in str(line.note)
        assert "matches none" not in str(line.note)

    def test_an_absent_status_reports_a_code_variant_none_of_the_statuses_selects_raw(self) -> None:
        """``…001.011`` without a status is accepted; the line carries the raw variant, which is none of the three."""
        code = "IE.N.SFH.10.Gen.ReEx.001.011"
        system = translate(baseline(building__construction_year=2015, building__tabula_building_code=code))

        assert constructor_of(system, Targets.BUILDING)["building_code"] == code  # type: ignore[index]
        line = system.report.line("house.building.retrofit_status")
        assert line is not None and line.status is ReportStatus.DEFAULTED
        assert line.value == "011"
        assert "own variant 011, which matches none of the three retrofit statuses" in str(line.note)
        assert "001 unrenovated, 002 usual_refurb, 003 advanced_refurb" in str(line.note)

    def test_a_band_without_the_variant_falls_back_to_the_existing_state_approximated(self) -> None:
        """An Irish detached house of 2015 has no 002: 001, approximated, with the gap named."""
        system = translate(undescribed(building__construction_year=2015, building__retrofit_status="usual_refurb"))

        code = constructor_of(system, Targets.BUILDING)["building_code"]  # type: ignore[index]
        assert code == "IE.N.SFH.10.Gen.ReEx.001.001"
        line = system.report.line("house.building.retrofit_status")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert "no variant 002 (usual_refurb)" in str(line.note)
        year = system.report.line("house.building.construction_year")
        assert year is not None and year.status is ReportStatus.USED

    def test_insulation_on_an_undescribed_facade_starts_from_the_variants_u_value(self) -> None:
        """§4.3's U_existing is the row's: 0.32 W/(m2K) for IE.N.SFH.05's variant 002, by hand.

        120 mm of EPS at 0.0355 W/mK: 1 / (1/0.32 + 0.12/0.0355) = 1 / (3.125 + 3.380282) = 0.153721.
        """
        document = undescribed(building__retrofit_status="usual_refurb")
        document["measures"] = [
            measure for measure in ContractFiles.request_mockup()["measures"] if measure["id"] == "external_insulation"
        ]

        system = translate(document)

        facade = config_of(system, Targets.BUILDING)[U_FIELDS["facade"]]
        assert facade == pytest.approx(1 / (1 / 0.32 + 0.12 / 0.0355))
        assert facade == pytest.approx(0.153721, abs=1e-6)
        line = system.report.line("house.building.facade.u_value_in_watt_per_m2_per_kelvin")
        assert line is not None and line.status is ReportStatus.DEFAULTED
        assert "not in the request: TABULA IE.N.SFH.05.Gen.ReEx.001.002" in str(line.note)
        assert "fixes its transmission adjustment factor" in str(line.note)
        assert "the factor switches from the row's 1 to the fixed 1" in str(line.note)

    def test_every_leaf_of_an_undescribed_house_is_accounted_for(self) -> None:
        """No U-value in, a line for every element out."""
        document = undescribed(building__retrofit_status="advanced_refurb")

        system = translate(document)

        system.report.assert_complete(document)
        for element in ELEMENTS:
            assert system.report.has(f"house.building.{element}.u_value_in_watt_per_m2_per_kelvin")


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

    def test_every_measure_appears_once_with_its_options(self) -> None:
        """Five measures in, five entries out, in package order."""
        document = copy.deepcopy(ContractFiles.request_mockup())

        system = translate(document)

        entries = system.report.to_json()["measures"]
        assert [entry["id"] for entry in entries] == [measure["id"] for measure in document["measures"]]

    def test_every_default_carries_the_value_it_applied(self) -> None:
        """A default without its value is a sentence nobody can check."""
        system = translate(baseline())

        for line in system.report.lines():
            if line.status is ReportStatus.DEFAULTED:
                assert line.value is not None, line.path

    def test_a_not_implemented_line_carries_its_entry_note_and_nothing_else(self) -> None:
        """Only the list may produce that status, and the note is the list's, verbatim."""
        system = translate(baseline())

        line = system.report.line("house.occupancy.number_of_residents")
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
        assert body["translator"]["request_schema_version"] == 1


@pytest.mark.base
class TestTheEconomicsOnlyLeaves:
    """The request leaves that feed the economic context and no simulation component."""

    @pytest.mark.parametrize("stated", [None, 2008.0])
    def test_the_dated_boiler_is_reported_used_with_its_year(self, stated: Optional[float]) -> None:
        """The mockup dates its boiler; an integral float is the same year, reported as an int."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        if stated is not None:
            document["house"]["heating"]["installation_year"] = stated
        expected = int(document["house"]["heating"]["installation_year"])

        line = translate(document).report.line("house.heating.installation_year")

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
        document["house"]["building"][element]["installation_year"] = 1995
        if not measure:
            document["measures"] = [m for m in document["measures"] if m["id"] != "external_insulation"]
        if not has_area:
            # The mockup states no roof area, so a Building roof area of zero leaves it none at all.
            assert "area_in_m2" not in document["house"]["building"][element]
            simulated = SimulatedEnvelope.information

            def without_the_area(envelope: SimulatedEnvelope) -> Any:
                information = copy.copy(simulated(envelope))
                setattr(information, SimulatedEnvelope.config_field(ThermalElement(element)), 0.0)
                return information

            monkeypatch.setattr(SimulatedEnvelope, "information", without_the_area)

        line = translate(document).report.line(f"house.building.{element}.installation_year")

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
        index = next(i for i, measure in enumerate(document["measures"]) if measure["id"] == "external_insulation")

        line = translate(document).report.line(f"measures[{index}].cost")

        assert line is not None
        assert line.status is ReportStatus.USED
        assert line.target == Translator.ECONOMICS_TARGET
        assert line.value == document["measures"][index]["cost"]

    def test_a_cost_block_on_a_heating_system_measure_is_not_implemented_yet(self) -> None:
        """The heat pump is priced from HiSim's cost database, and the report says the block is unread."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        heating = next(measure for measure in document["measures"] if measure["id"] == "heating_system")
        heating["cost"] = {"min_in_euro_per_m2": 80, "max_in_euro_per_m2": 120, "source": "materials.yaml measure_costs IE, a test / a band"}
        index = document["measures"].index(heating)

        line = translate(document).report.line(f"measures[{index}].cost")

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

    def test_the_file_is_named_after_what_it_contains(self) -> None:
        """``renovisor_<hash>.energy_system.yaml``, with the same hash inside as a name."""
        system = translate(baseline())

        assert system.file_name.startswith("renovisor_")
        assert system.file_name.endswith(".energy_system.yaml")
        assert system.model.name == system.file_name[: -len(".energy_system.yaml")]


@pytest.mark.base
class TestABungalowIsADetachedHouseWithItsShape:
    """renovisorissues #76 point 4: the storeys are not used, and the report says so in words (hisim-9b0m)."""

    def test_the_report_names_the_typology_and_the_unused_storeys(self) -> None:
        """building_type reads "detached house"; number_of_storeys is not_implemented_yet with the list's note."""
        document = baseline(building__building_type="bungalow", building__number_of_storeys=1)
        system = translate(document)

        building_type = system.report.line("house.building.building_type")
        assert building_type is not None and building_type.status is ReportStatus.APPROXIMATED
        assert "simulated as a detached house (TABULA SFH), with that archetype's storeys and shape" in (
            building_type.note or ""
        )
        storeys = system.report.line("house.building.number_of_storeys")
        assert storeys is not None and storeys.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "keeps the shape of its TABULA archetype" in (storeys.note or "")
        assert "two houses that differ only in their storeys are simulated alike" in (storeys.note or "")

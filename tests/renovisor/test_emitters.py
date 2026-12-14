"""The emitters of a RenoVisor house on the design day: kept or new, the heat pump's rating and flag (a).

Bead hisim-renovisor-base-emitters-dwm9, spec ``roadmap/emitters_and_room_temperature_spec.md`` D2, D3, D5, D6,
§4.5 and §4.6, and the owner decisions of 2026-11-30: a package without the emitter measure keeps the emitters of
the house before any measure, rated at its heating load; with the measure the new ones are sized to give 1.1 times
the package's load in its rooms (amended 2026-12-08); the heat pump is rated at the design-day supply those emitters need; and the result flags a
generator whose maximal supply is below it.

The static functions of :mod:`hisim.renovisor.emitters` are tested directly; the translator is tested on the
mockup's Irish house of 1975 and on the two capability probes of the emitter pair; flag (a) is tested on the
realized configuration of the translated twins, which is what the run's realized record states.
"""

import copy
import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional

import pytest

from hisim.components.heat_distribution_system import HeatDistributionControllerConfig, HeatDistributionSystemType
from hisim.energy_system.executor import build_energy_system, write_records
from hisim.energy_system.path_resolver import PathResolver
from hisim.energy_system.record import ConfigBlockWriter
from hisim.loadtypes import DesignSupplyClass
from hisim.renovisor.capabilities import ProbeSet
from hisim.renovisor.constants import DesignTemperatures
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import RealizedTwin
from hisim.renovisor.emitters import (
    DesignDay,
    DesignDaySupply,
    EmitterOrigin,
    EmitterRating,
    GeneratorReach,
    HouseDesignCondition,
    RealizedDesignDay,
)
from hisim.renovisor.apply import apply
from hisim.renovisor.kpis import HeatingAdequacySources, KpiField
from hisim.renovisor.request import Request
from hisim.renovisor.result import ResultBuilder
from hisim.renovisor.translate import BaseFiles, Targets, TranslatedSystem, Translator
from hisim.renovisor.vocabulary import ReportStatus
from hisim.renovisor.whitelist import Whitelist
from hisim.simulationparameters import SimulationParameters

BASE_FILES = Path(__file__).resolve().parents[2] / "energy_systems"

#: The heat-pump twin's generator, the one ``flow_temperature_in_celsius`` is written onto.
HEAT_PUMP = "MoreAdvancedHeatPumpHPLib"

#: The package entries the tests combine, the capability probe set's smallest ones.
HEAT_PUMP_MEASURE = {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}
NEW_RADIATORS = {"id": "heat_distribution_system", "options": {"type_of_system": "conventional_radiator"}}


def translate(document: Mapping[str, Any]) -> TranslatedSystem:
    """Validate, apply and translate one request document."""
    whitelist = Whitelist.load()
    request = Request.parse(copy.deepcopy(dict(document)))
    applied = apply(request, request.measures, whitelist)
    return Translator(BASE_FILES, whitelist).translate(request, applied)


def mockup(measures: List[Dict[str, Any]], country: str = "IE") -> Dict[str, Any]:
    """Return the vendored mockup with the given package and country."""
    document = copy.deepcopy(ContractFiles.request_mockup())
    document["package"]["measures"] = measures
    document["home_inventory"]["location"]["country_code"] = country
    return document


def insulation() -> Dict[str, Any]:
    """Return the external-insulation package the capability probes send."""
    return ProbeSet.package("external_insulation")


def selected_entry(system: TranslatedSystem, component: str) -> Any:
    """Return one component entry of the translated model's selected world."""
    model = system.model
    if component in model.components:
        return model.components[component]
    for group in model.groups.values():
        if group.enabled and component in group.components:
            return group.components[component]
    for variant in model.variants.values():
        option = variant.options[variant.selected]
        if component in option.components:
            return option.components[component]
    raise KeyError(component)


def realized(system: TranslatedSystem) -> Dict[str, Any]:
    """Return every realized configuration of a translated twin, by component name, without a run."""
    return {name: config for name, _, config in RealizedTwin.of(system.model).components}


def realized_record(system: TranslatedSystem) -> Any:
    """Return the translated twin as its realized record states it: plain config blocks, class paths."""
    writer = ConfigBlockWriter(PathResolver.default())
    twin = RealizedTwin.of(system.model)
    classes = {name: entry.class_path for name, entry in _all_entries(system).items()}
    return SimpleNamespace(
        components={
            name: SimpleNamespace(config=writer.block(name, config), class_path=classes[name])
            for name, _, config in twin.components
        }
    )


def _all_entries(system: TranslatedSystem) -> Dict[str, Any]:
    """Return every entry of the selected world, by name."""
    model = system.model
    entries = dict(model.components)
    for group in model.groups.values():
        if group.enabled:
            entries.update(group.components)
    for variant in model.variants.values():
        entries.update(variant.options[variant.selected].components)
    return entries


def line(system: TranslatedSystem, path: str) -> Any:
    """Return the mapping report's line for one path."""
    found = system.report.line(path)
    assert found is not None, path
    return found


@pytest.mark.base
class TestHouseDesignCondition:
    """The heating load the translator rates emitters with is the building's own sizing fact."""

    def test_a_milder_design_temperature_gives_a_smaller_load(self) -> None:
        """Ireland's -3 °C against Aachen's -7 °C: the house loses less heat on its design day."""
        config = {"building_code": "IE.N.SFH.05.Gen.ReEx.001.001", "absolute_conditioned_floor_area_in_m2": 140.0,
                  "number_of_apartments": 1}

        at_minus_three = HouseDesignCondition.of(config, -3.0, room_set_temperature_in_celsius=21.0)
        at_minus_seven = HouseDesignCondition.of(config, -7.0, room_set_temperature_in_celsius=21.0)

        assert 0.0 < at_minus_three.heating_load_in_watt < at_minus_seven.heating_load_in_watt

    def test_it_is_the_load_the_run_sizes_with(self) -> None:
        """The translator's numbers equal the realized heating curve's, for the house before and after a package.

        The room set temperature is the room thermostat's, which the curve is sized for through the fact.
        """
        for measures in ([], [HEAT_PUMP_MEASURE, insulation()]):
            system = translate(mockup(measures))
            realized_configs = realized(system)
            curve = realized_configs["HeatingCurveController"]

            condition = HouseDesignCondition.of(
                _building_config(system),
                DesignTemperatures.BY_COUNTRY["IE"],
                room_set_temperature_in_celsius=realized_configs["RoomThermostat"].set_heating_temperature_in_celsius,
            )
            assert condition.heating_load_in_watt == pytest.approx(curve.building_heating_load_in_watt)
            assert condition.room_set_temperature_in_celsius == curve.set_heating_temperature_for_building_in_celsius


def _building_config(system: TranslatedSystem) -> Dict[str, Any]:
    """Return the translated Building's config merged with its constructor arguments."""
    entry = selected_entry(system, Targets.BUILDING)
    merged = dict(entry.config)
    merged.update(entry.constructor.arguments)
    return merged


@pytest.mark.base
class TestEmitterRating:
    """D2 and D3 amended: kept emitters at the base case's load, new ones at 1.1 times the package's in its rooms."""

    def test_kept_emitters_are_rated_at_the_base_cases_load(self) -> None:
        """No margin and no conversion to the room: the radiators were sized for the house before any measure."""
        assert EmitterRating.in_watt(
            origin=EmitterOrigin.KEPT,
            package_heating_load_in_watt=6030.0,
            base_case_heating_load_in_watt=16270.0,
            room_set_temperature_in_celsius=21.0,
            emitter_type=HeatDistributionSystemType.RADIATOR,
        ) == 16270.0

    @pytest.mark.parametrize("origin", [EmitterOrigin.NEW_BY_MEASURE, EmitterOrigin.FIRST_WATER_CIRCUIT])
    @pytest.mark.parametrize(
        "room_set_temperature_in_celsius, emitter_type, load_in_watt, rating_in_watt",
        [
            (20.0, HeatDistributionSystemType.RADIATOR, 6030.0, 6633.0),
            (21.0, HeatDistributionSystemType.RADIATOR, 11439.0, 12987.27),
            (22.0, HeatDistributionSystemType.FLOORHEATING, 6030.0, 8329.26),
        ],
    )
    def test_new_emitters_are_rated_by_the_sized_fields_own_rule(
        self,
        origin: EmitterOrigin,
        room_set_temperature_in_celsius: float,
        emitter_type: HeatDistributionSystemType,
        load_in_watt: float,
        rating_in_watt: float,
    ) -> None:
        """1.1 L at 20 °C; in a warmer room the rating at 20 °C is larger (HeatDistributionControllerConfig's law)."""
        assert origin.is_new()
        rating = EmitterRating.in_watt(
            origin=origin,
            package_heating_load_in_watt=load_in_watt,
            base_case_heating_load_in_watt=16270.0,
            room_set_temperature_in_celsius=room_set_temperature_in_celsius,
            emitter_type=emitter_type,
        )

        assert rating == pytest.approx(rating_in_watt, abs=0.01)
        assert rating == HeatDistributionControllerConfig.emitter_design_load_for(
            heating_load_of_building_in_watt=load_in_watt,
            set_heating_temperature_for_building_in_celsius=room_set_temperature_in_celsius,
            heating_system=emitter_type,
            emitter_design_supply_class=DesignSupplyClass.CONVENTIONAL,
        )

    def test_a_request_without_measures_rates_its_own_emitters_at_its_own_load(self) -> None:
        """No margin and no other house: the request is its own base case."""
        assert not EmitterOrigin.OWN.is_new()
        assert EmitterRating.in_watt(
            origin=EmitterOrigin.OWN,
            package_heating_load_in_watt=16781.0,
            base_case_heating_load_in_watt=16781.0,
            room_set_temperature_in_celsius=21.0,
            emitter_type=HeatDistributionSystemType.RADIATOR,
        ) == 16781.0

    @pytest.mark.parametrize(
        "own_base_case, emitter_measure, base_case_has_water_circuit, origin",
        [
            (True, False, True, EmitterOrigin.OWN),
            (False, False, True, EmitterOrigin.KEPT),
            (False, True, True, EmitterOrigin.NEW_BY_MEASURE),
            (False, True, False, EmitterOrigin.NEW_BY_MEASURE),
            (False, False, False, EmitterOrigin.FIRST_WATER_CIRCUIT),
        ],
    )
    def test_the_origin_of_the_emitters(
        self, own_base_case: bool, emitter_measure: bool, base_case_has_water_circuit: bool, origin: EmitterOrigin
    ) -> None:
        """Kept only when the house before any measure had a water circuit and the package does not replace it."""
        assert EmitterRating.origin(
            own_base_case=own_base_case,
            emitter_measure=emitter_measure,
            base_case_has_water_circuit=base_case_has_water_circuit,
        ) is origin

    def test_every_origin_has_a_note_with_its_numbers(self) -> None:
        """The report says which rule rated the emitters, and with which numbers; for new ones, in which room."""
        for origin in EmitterOrigin:
            note = EmitterRating.note(origin, 12987.0, 11439.0, 21.0)
            assert "12987 W" in note
            assert ("11439 W" in note) is origin.is_new()
            assert ("in rooms at 21 °C, 12987 W at 20 °C" in note) is origin.is_new()


@pytest.mark.base
class TestDesignDay:
    """T_dd, the supply the heating curve sets on the design day for the emitters a house has (§4.3)."""

    def test_the_owners_example_of_kept_radiators(self) -> None:
        """70/55 °C radiators of 16,270 W in a 20 °C house of 6,030 W need 45.1 °C (§4.3's table)."""
        design_day = DesignDay(
            building_heating_load_in_watt=6030.0,
            emitter_design_load_in_watt=16270.0,
            room_set_temperature_in_celsius=20.0,
            emitter_type=HeatDistributionSystemType.RADIATOR,
        )

        assert design_day.supply_temperature_in_celsius() == pytest.approx(45.1, abs=0.05)

    @pytest.mark.parametrize(
        "emitter_type, supply",
        [
            (HeatDistributionSystemType.FLOORHEATING, 35.0),
            (HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, 55.0),
            (HeatDistributionSystemType.RADIATOR, 70.0),
        ],
    )
    @pytest.mark.parametrize("room_set_temperature_in_celsius", [20.0, 21.0, 24.0])
    def test_new_emitters_reach_exactly_their_design_supply(
        self, emitter_type: HeatDistributionSystemType, supply: float, room_set_temperature_in_celsius: float
    ) -> None:
        """Rated by the sized field's rule, the margin on the size and on the curve cancel in any room (D3, D5 amended)."""
        design_day = DesignDay(
            building_heating_load_in_watt=8000.0,
            emitter_design_load_in_watt=EmitterRating.in_watt(
                origin=EmitterOrigin.NEW_BY_MEASURE,
                package_heating_load_in_watt=8000.0,
                base_case_heating_load_in_watt=8000.0,
                room_set_temperature_in_celsius=room_set_temperature_in_celsius,
                emitter_type=emitter_type,
            ),
            room_set_temperature_in_celsius=room_set_temperature_in_celsius,
            emitter_type=emitter_type,
        )

        assert design_day.supply_temperature_in_celsius() == pytest.approx(supply)

    def test_a_written_rating_runs_hotter_in_a_warmer_room(self) -> None:
        """A rating at 20 °C gives less heat in a 21 °C room, so the curve asks for a hotter supply (2026-12-08)."""
        at_twenty, at_twenty_one = (
            DesignDay(16781.0, 16781.0, room, HeatDistributionSystemType.RADIATOR).supply_temperature_in_celsius()
            for room in (20.0, 21.0)
        )

        assert at_twenty < at_twenty_one == pytest.approx(75.03, abs=0.01)

    @pytest.mark.parametrize("supply, rating", [(35.0, 52.0), (52.0, 52.0), (60.27, 60.27), (73.73, 73.73)])
    def test_a_heat_pump_is_rated_at_the_design_day_supply_but_not_below_52_degrees(
        self, supply: float, rating: float
    ) -> None:
        """max(T_dd, 52 °C): never smaller than the twins' machine until fpqz.5 (owner decision 2026-12-01)."""
        assert DesignDay.HEAT_PUMP_MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS == 52.0
        assert DesignDay.heat_pump_rating_flow_temperature_in_celsius(supply) == rating

    def test_the_note_names_the_emitters_the_house_t_dd_and_the_rating_written(self) -> None:
        """The report's sentence carries the numbers it was computed from and the field the rating landed on."""
        design_day = DesignDay(6030.0, 16270.0, 20.0, HeatDistributionSystemType.RADIATOR)
        note = design_day.note("HeatPump.config.flow_temperature_in_celsius")

        assert "RADIATOR" in note
        assert "16270 W" in note
        assert "6030 W" in note
        assert "45.1 °C" in note
        assert "heated to 20 °C" in note
        assert "HeatPump.config.flow_temperature_in_celsius is written as max(T_dd, 52 °C) = 52.0 °C" in note


@pytest.mark.base
class TestRealizedDesignDay:
    """The same T_dd, read from a realized heating curve, whose emitter type the record writes by name."""

    def test_a_member_and_its_name_give_the_same_supply(self) -> None:
        """70/55 °C radiators rated at exactly the house's load need 73.8 °C (§4.3)."""
        curve = {
            "building_heating_load_in_watt": 16781.0,
            "emitter_design_load_in_watt": 16781.0,
            "set_heating_temperature_for_building_in_celsius": 20.0,
            "heat_distribution_system_type": HeatDistributionSystemType.RADIATOR,
        }
        by_name = dict(curve, heat_distribution_system_type="RADIATOR")

        assert RealizedDesignDay.supply_temperature_in_celsius(curve) == pytest.approx(73.8, abs=0.05)
        assert RealizedDesignDay.supply_temperature_in_celsius(by_name) == RealizedDesignDay.supply_temperature_in_celsius(curve)


@pytest.mark.base
class TestGeneratorReach:
    """The hottest supply a generator delivers on the design day (owner decision 2026-11-30)."""

    @pytest.mark.parametrize("design_temperature, maximal", [(-7.0, 56.72), (-3.0, 63.76), (0.0, 69.04)])
    def test_the_generic_air_water_line(self, design_temperature: float, maximal: float) -> None:
        """69.04 + 1.759 T_ref, hplib's COP-1 line of the Generic group 1 (RESULTS.md of hp-reachable-supply)."""
        reach = GeneratorReach.heat_pump_maximal_supply_temperature_in_celsius(
            model="Generic",
            group_id=1,
            heating_reference_temperature_in_celsius=design_temperature,
            flow_temperature_in_celsius=35.0,
            thermal_power_in_watt=9000.0,
        )

        assert reach == pytest.approx(maximal, abs=0.01)

    def test_the_line_does_not_depend_on_the_size_or_the_rating_point(self) -> None:
        """6 kW at W35 and 16 kW at W52 reach the same outlet."""
        small = GeneratorReach.heat_pump_maximal_supply_temperature_in_celsius(
            model="Generic", group_id=1, heating_reference_temperature_in_celsius=-3.0,
            flow_temperature_in_celsius=35.0, thermal_power_in_watt=6000.0,
        )
        large = GeneratorReach.heat_pump_maximal_supply_temperature_in_celsius(
            model="Generic", group_id=1, heating_reference_temperature_in_celsius=-3.0,
            flow_temperature_in_celsius=52.0, thermal_power_in_watt=16000.0,
        )

        assert small == pytest.approx(large)

    def test_a_machine_hplib_cannot_rate_below_minus_seven_fails_loudly(self) -> None:
        """The Dutch -10 °C: hplib refuses the generic air/water machine, as the run's heat pump does (4g9.136)."""
        with pytest.raises(ValueError, match="COP too low"):
            GeneratorReach.heat_pump_maximal_supply_temperature_in_celsius(
                model="Generic", group_id=1, heating_reference_temperature_in_celsius=-10.0,
                flow_temperature_in_celsius=35.0, thermal_power_in_watt=9000.0,
            )

    def test_each_generator_class(self) -> None:
        """A heat pump's line, a boiler's configured maximum, and nothing for a substation."""
        heat_pump = {"model": "Generic", "group_id": 1, "heating_reference_temperature_in_celsius": -7.0,
                     "flow_temperature_in_celsius": 52.0, "set_thermal_output_power_in_watt": 9000.0}

        assert GeneratorReach.maximal_supply_temperature_in_celsius(HEAT_PUMP, heat_pump) == pytest.approx(56.72, abs=0.01)
        assert GeneratorReach.maximal_supply_temperature_in_celsius(
            "GenericBoiler", {"maximal_flow_temperature_in_celsius": 80.0}
        ) == 80.0
        assert GeneratorReach.maximal_supply_temperature_in_celsius("DistrictHeating", {}) is None


@pytest.mark.base
class TestDesignDaySupply:
    """Flag (a): T_dd against the generator's reach, from the realized record."""

    @pytest.mark.parametrize(
        "maximal, flag", [(63.76, True), (80.0, False), (None, None)]
    )
    def test_cannot_reach(self, maximal: Optional[float], flag: Optional[bool]) -> None:
        """Above the reach is flagged; a generator with no stated maximum has no flag."""
        supply = DesignDaySupply(
            required_supply_temperature_in_celsius=73.7,
            maximal_supply_temperature_in_celsius=maximal,
            generator="Generator",
            source="",
        )

        assert supply.cannot_reach() is flag

    def test_a_heat_pump_on_the_unrenovated_houses_radiators_is_flagged(self) -> None:
        """Bead dwm9's done-when: 70/55 °C radiators of the base case at their own load need 75.0 °C at -3 °C.

        73.7 °C before the 2026-12-08 amendment: the rating at 20 °C gives the 21 °C rooms 3 % less heat.
        """
        system = translate(mockup([HEAT_PUMP_MEASURE]))

        supply = DesignDaySupply.of_realized(realized_record(system), BaseFiles.generator_component(system.base_file_name))

        assert supply is not None
        assert supply.required_supply_temperature_in_celsius == pytest.approx(75.03, abs=0.01)
        assert supply.maximal_supply_temperature_in_celsius == pytest.approx(63.76, abs=0.01)
        assert supply.cannot_reach() is True
        assert "-3 °C outside" in supply.source

    def test_a_heat_pump_on_the_kept_radiators_of_an_insulated_house_is_not_flagged(self) -> None:
        """The insulated house needs 61.6 °C from its oversized old radiators, below the line's 63.8 °C at -3 °C."""
        system = translate(mockup([HEAT_PUMP_MEASURE, insulation()]))

        supply = DesignDaySupply.of_realized(realized_record(system), HEAT_PUMP)

        assert supply is not None
        assert supply.required_supply_temperature_in_celsius < 63.76 < 70.0
        assert supply.cannot_reach() is False

    def test_a_heat_pump_on_new_70_55_radiators_is_flagged(self) -> None:
        """New 70/55 °C radiators need exactly 70 °C (§4.5 amended), above the heat pump's line."""
        system = translate(mockup([HEAT_PUMP_MEASURE, insulation(), NEW_RADIATORS]))

        supply = DesignDaySupply.of_realized(realized_record(system), HEAT_PUMP)

        assert supply is not None
        assert supply.required_supply_temperature_in_celsius == pytest.approx(70.0)
        assert supply.cannot_reach() is True

    def test_a_gas_boiler_reaches_the_kept_radiators(self) -> None:
        """The unrenovated house's own gas boiler and radiators: 75.0 °C against the boiler's 80 °C."""
        system = translate(mockup([]))

        supply = DesignDaySupply.of_realized(realized_record(system), BaseFiles.generator_component(system.base_file_name))

        assert supply is not None
        assert supply.maximal_supply_temperature_in_celsius == 80.0
        assert supply.cannot_reach() is False

    def test_a_house_without_a_water_circuit_has_no_flag(self) -> None:
        """Direct electric heating: no heat distribution controller, no T_dd."""
        system = translate(mockup([{"id": "heating_system", "options": {"type_of_system": "electric_heating"}}]))

        assert DesignDaySupply.of_realized(
            realized_record(system), BaseFiles.generator_component(system.base_file_name)
        ) is None

    def test_a_generator_the_record_does_not_carry_is_an_error(self) -> None:
        """The twin always carries its generator, so a missing one is not quietly unflagged."""
        system = translate(mockup([]))

        with pytest.raises(KeyError):
            DesignDaySupply.of_realized(realized_record(system), "NoSuchGenerator")


@pytest.mark.base
class TestTheTranslatorRatesTheEmitters:
    """D2, D3 and §4.6 on the mockup's Irish house of 1975 and on the capability probes of the emitter pair."""

    def test_a_package_without_the_emitter_measure_keeps_the_base_cases_emitters(self) -> None:
        """The probe pair's first half: written Q_n is the unrenovated house's load, though the package insulates."""
        base_case = translate(mockup([]))
        system = translate(mockup([HEAT_PUMP_MEASURE, insulation()]))
        base_case_load = realized(base_case)["HeatingCurveController"].building_heating_load_in_watt
        package = realized(system)

        written = selected_entry(system, Targets.HEAT_DISTRIBUTION_CONTROLLER).config[EmitterRating.FIELD]
        assert written == pytest.approx(base_case_load)
        assert package["HeatDistributionController"].emitter_design_load_in_watt == pytest.approx(base_case_load)
        assert package["HeatingCurveController"].building_heating_load_in_watt < base_case_load
        rating = line(system, EmitterRating.REPORT_PATH)
        assert rating.status is ReportStatus.DEFAULTED
        assert "keeps the emitters" in rating.note

    def test_a_package_with_the_emitter_measure_sizes_new_emitters_to_its_own_load(self) -> None:
        """The probe pair's second half: the field stays AUTO, and the report states the rating its rule resolves to.

        1.1 times the package's 11,587 W in the 21 °C rooms is 13,155 W at 20 °C (12,746 W, 1.1 L, before the
        2026-12-08 amendment).
        """
        system = translate(mockup([HEAT_PUMP_MEASURE, insulation(), NEW_RADIATORS]))
        package = realized(system)
        resolved = package["HeatDistributionController"].emitter_design_load_in_watt

        assert EmitterRating.FIELD not in selected_entry(system, Targets.HEAT_DISTRIBUTION_CONTROLLER).config
        assert resolved == pytest.approx(13155.2, abs=0.1)
        rating = line(system, EmitterRating.REPORT_PATH)
        assert rating.value == pytest.approx(resolved)
        assert "1.1 x the package's heating load in rooms at 21 °C" in rating.note

    def test_the_request_without_measures_is_its_own_base_case(self) -> None:
        """The baseline keeps its own emitters at its own load, and the report does not speak of a package."""
        system = translate(mockup([]))
        curve = realized(system)["HeatingCurveController"]

        assert curve.emitter_design_load_in_watt == pytest.approx(curve.building_heating_load_in_watt)
        note = line(system, EmitterRating.REPORT_PATH).note
        assert "its own base case" in note
        assert "package" not in note

    def test_a_heat_pump_bringing_the_first_water_circuit_gets_new_emitters(self) -> None:
        """A heat pump in a directly electrically heated house of 16,781 W gets new emitters of 19,052 W.

        Owner decision 2026-12-05: without the emitter measure too, the emitters are new, sized to give 1.1 times the
        package's load in its 21 °C rooms (18,459 W, 1.1 L, before the 2026-12-08 amendment), not kept at the base
        case's 16,781 W. The inventory states conventional radiators, which the base case's electric twin never ran.
        """
        document = mockup([HEAT_PUMP_MEASURE])
        document["home_inventory"]["already_performed_measures"]["heating_system"] = {"type_of_system": "electric_heating"}
        system = translate(document)
        package = realized(system)
        load = package["HeatingCurveController"].building_heating_load_in_watt

        assert load == pytest.approx(16781.0, abs=1.0)
        assert EmitterRating.FIELD not in selected_entry(system, Targets.HEAT_DISTRIBUTION_CONTROLLER).config
        resolved = package["HeatDistributionController"].emitter_design_load_in_watt
        assert resolved == pytest.approx(19052.3, abs=0.1)
        rating = line(system, EmitterRating.REPORT_PATH)
        assert rating.value == pytest.approx(resolved)
        assert "has no water circuit, so the package's emitters are new" in rating.note
        assert package[HEAT_PUMP].flow_temperature_in_celsius == pytest.approx(70.0)

    @pytest.mark.parametrize(
        "measures",
        [
            [HEAT_PUMP_MEASURE],
            [HEAT_PUMP_MEASURE, {"id": "external_insulation"}],
            [HEAT_PUMP_MEASURE, {"id": "external_insulation"}, NEW_RADIATORS],
            [HEAT_PUMP_MEASURE, {"id": "heat_distribution_system", "options": {"type_of_system": "surface_heating"}}],
        ],
        ids=["unrenovated", "kept emitters", "new emitters", "new floor heating"],
    )
    def test_the_heat_pump_is_rated_at_the_design_day_supply_the_run_sets_but_not_below_52_degrees(
        self, measures: List[Dict[str, Any]]
    ) -> None:
        """The written flow temperature is max(the realized curve's own T_dd, 52 °C), and the report says so."""
        packages = [insulation() if entry == {"id": "external_insulation"} else entry for entry in measures]
        system = translate(mockup(packages))
        configs = realized(system)
        supply = RealizedDesignDay.supply_temperature_in_celsius(dataclasses.asdict(configs["HeatingCurveController"]))

        assert configs[HEAT_PUMP].flow_temperature_in_celsius == pytest.approx(max(supply, 52.0))
        design_day = line(system, DesignDay.REPORT_PATH)
        assert design_day.value == pytest.approx(supply)
        assert design_day.target is None
        assert f"{Targets.describe(HEAT_PUMP, Targets.FLOW_TEMPERATURE)} is written as max(T_dd, 52 °C) = " \
               f"{max(supply, 52.0):.1f} °C" in design_day.note

    def test_the_capability_probes_of_the_pair_translate_kept_and_new(self) -> None:
        """The two probes the capability document runs: the rating written once, left to the rule once."""
        probes = {probe.name: probe for probe in ProbeSet.build()}
        anchor = ProbeSet.anchor()
        kept = translate(probes["pair:heat_pump_and_external_insulation_keeping_the_emitters"].document(anchor))
        new = translate(probes["pair:heat_pump_and_external_insulation_with_new_emitters"].document(anchor))

        assert EmitterRating.FIELD in selected_entry(kept, Targets.HEAT_DISTRIBUTION_CONTROLLER).config
        assert EmitterRating.FIELD not in selected_entry(new, Targets.HEAT_DISTRIBUTION_CONTROLLER).config

    def test_a_stated_flow_temperature_is_listed_on_a_heat_pump(self) -> None:
        """It described the old circuit; the heat pump is rated at the emitters' supply instead."""
        document = mockup([])
        document["home_inventory"]["already_performed_measures"]["heating_system"] = {"type_of_system": "air_source_heat_pump"}
        document["home_inventory"]["already_performed_measures"]["heat_distribution_system"]["design_flow_temperature_in_celsius"] = 40
        system = translate(document)

        stated = line(system, "home_inventory.already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius")
        assert stated.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "design day" in stated.note
        assert realized(system)[HEAT_PUMP].flow_temperature_in_celsius != 40

    @pytest.mark.parametrize(
        "generator, reason",
        [
            ("conventional_oil_heating", "boilers follow the heating curve"),
            ("district_heating", "substation supplies the house's water circuit at the heating curve's temperature"),
            ("electric_heating", "direct electric heating has no water circuit"),
        ],
    )
    def test_a_stated_flow_temperature_is_listed_with_its_generators_own_reason(self, generator: str, reason: str) -> None:
        """Catches the boilers' sentence given to district heating or direct electric heating (owner decision 2026-12-08)."""
        document = mockup([])
        stage_zero = document["home_inventory"]["already_performed_measures"]
        stage_zero["heating_system"] = {"type_of_system": generator}
        stage_zero["heat_distribution_system"]["design_flow_temperature_in_celsius"] = 40

        stated = line(translate(document), "home_inventory.already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius")

        assert stated.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert reason in stated.note

    def test_a_stated_flow_temperature_a_measure_removed_is_approximated(self) -> None:
        """The old heat pump's value went with it; the new one is rated at its emitters' supply."""
        document = mockup([HEAT_PUMP_MEASURE])
        document["home_inventory"]["already_performed_measures"]["heating_system"] = {"type_of_system": "air_source_heat_pump"}
        document["home_inventory"]["already_performed_measures"]["heat_distribution_system"]["design_flow_temperature_in_celsius"] = 40
        system = translate(document)

        assert line(system, "home_inventory.already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius").status is ReportStatus.APPROXIMATED

    def test_direct_electric_heating_has_no_emitter_rating(self) -> None:
        """No water circuit, no rating and no design-day supply."""
        system = translate(mockup([{"id": "heating_system", "options": {"type_of_system": "electric_heating"}}]))

        assert system.report.line(EmitterRating.REPORT_PATH) is None
        assert system.report.line(DesignDay.REPORT_PATH) is None

    def test_a_gas_boiler_gets_the_rating_but_no_flow_temperature(self) -> None:
        """A boiler follows the curve; only the heat pump is rated at a flow temperature."""
        system = translate(mockup([]))

        assert system.report.line(EmitterRating.REPORT_PATH) is not None
        assert system.report.line(DesignDay.REPORT_PATH) is None

    def test_a_dutch_heat_pump_translates_at_minus_ten_and_is_left_to_fail_at_its_build(self) -> None:
        """Decision 3 of 2026-11-30: the translation does not hide the -10 °C hplib cannot rate (4g9.136)."""
        system = translate(mockup([HEAT_PUMP_MEASURE], country="NL"))

        assert realized(system)[HEAT_PUMP].heating_reference_temperature_in_celsius == -10.0


@pytest.mark.base
class TestTheResultReadsFlagAFromTheWrittenRecord:
    """Flag (a) in ``result.json``, read from the realized record the build writes to disk and loads again."""

    def test_a_package_keeping_a_solar_collector_gets_the_flag_and_the_design_day_supply(self, tmp_path: Path) -> None:
        """The solar twins' record once failed to load (its controller's empty config block), which dropped flag (a).

        The heat pump and external insulation keep the base case's radiators and the house's solar collector; the
        twin is built for one day without a simulation, its records are written, and the result builder reads them.
        The occupancy reads its predefined profile, as the build alone needs no new load profile.
        """
        document = mockup([HEAT_PUMP_MEASURE, insulation()])
        document["home_inventory"]["already_performed_measures"]["solar_thermal_system"] = {"supplies": "dhw_only"}
        whitelist = Whitelist.load()
        request = Request.parse(document)
        applied = apply(request, request.measures, whitelist)
        system = Translator(BASE_FILES, whitelist).translate(request, applied)
        energy_system = tmp_path / system.file_name
        energy_system.write_text(system.yaml_text.replace("USE_LOCAL_LPG", "USE_PREDEFINED_PROFILE"), encoding="utf-8")
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
        parameters.result_directory = str(tmp_path / "results")
        write_records(build_energy_system(energy_system, parameters), str(tmp_path))

        result = ResultBuilder(request, applied, system, tmp_path, parameters).build({})

        reach = result["kpis"][KpiField.GENERATOR_REACH.value]
        supply = RealizedDesignDay.supply_temperature_in_celsius(dataclasses.asdict(realized(system)["HeatingCurveController"]))
        assert "solar_thermal" in system.base_file_name
        assert reach[HeatingAdequacySources.REQUIRED_SUPPLY]["value"] == pytest.approx(supply)
        assert reach[HeatingAdequacySources.CANNOT_REACH]["value"] is False
        assert not [entry for entry in result["missing"] if entry["field"].endswith(HeatingAdequacySources.CANNOT_REACH)]

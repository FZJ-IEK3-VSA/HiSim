"""Heat-pump design-day rating tests: no 52 °C floor, a refusal outside 12 to 90 °C, and the kept heat pump's price.

- A heat pump is rated at the emitters' design-day supply T_dd, without the former 52 °C floor; a T_dd that is not
  finite or lies outside the assemblies' 12 to 90 °C fails loudly.
- An untouched existing heat pump keeps its ``baseline_twin`` size in the economic register, so its renewal cost is
  identical in the do-nothing reference and in a plan that only changes the emitters.
"""

import copy
from typing import Any, Dict, List, Mapping, Optional

import pytest

from hisim.loadtypes import ComponentType, DesignSupplyClass, HeatDistributionSystemType
from hisim.renovisor.apply import apply
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import RealizedTwin
from hisim.renovisor.emitters import DesignDay, EmitterOrigin, EmitterRating
from hisim.renovisor.request import Request
from hisim.renovisor.translate import TranslatedSystem, Translator
from hisim.renovisor.whitelist import TranslatorError, Whitelist

pytestmark = pytest.mark.base

HEAT_PUMP = "heating-HeatPump"
HEAT_PUMP_MEASURE = {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}


def _translate(document: Mapping[str, Any]) -> TranslatedSystem:
    """Validate, apply and translate one request document."""
    whitelist = Whitelist.load()
    request = Request.parse(copy.deepcopy(dict(document)))
    applied = apply(request, request.measures, whitelist)
    return Translator(whitelist).translate(request, applied)


def _mockup(measures: List[Dict[str, Any]], country: str = "IE") -> Dict[str, Any]:
    """Return the vendored mockup with the given package and country."""
    document = copy.deepcopy(ContractFiles.request_mockup())
    document["package"]["measures"] = measures
    document["home_inventory"]["location"]["country_code"] = country
    return document


def _realized(system: TranslatedSystem) -> Dict[str, Any]:
    """Return every realized configuration of a translated twin, by component name."""
    return {name: config for name, _, config in RealizedTwin.of(system.model).components}


class TestTheReportNamesTheDefrostMargin:
    """What the mapping report says about a heat pump's output beside the load of the Irish house, 16781 W."""

    LINE = "home_inventory.already_performed_measures.heating_system.power_w55_in_watt"

    @pytest.mark.parametrize(
        ("output_in_watt", "scops", "shortfall"),
        [
            (16000.0, {}, "it is below the house's heating load of 16781 W"),
            (18000.0, {}, "it covers the house's heating load of 16781 W, but not the 9% more that defrosting takes"),
            (18400.0, {}, None),
            (18400.0, {"scop_en14825_w35": 6.0, "scop_en14825_w55": 4.5}, "but not the 11% more that defrosting takes"),
            (None, {}, "sizes from the heating load, with a margin for defrosting where the design point has frost"),
        ],
    )
    def test_the_line_of_an_output(self, output_in_watt: Optional[float], scops: Dict[str, float], shortfall: Optional[str]) -> None:
        """The threshold is the size HiSim's own law gives the machine, its stated SCOPs included; a null names that law."""
        document = _mockup([])
        document["home_inventory"]["already_performed_measures"]["heating_system"] = {
            "type_of_system": "air_source_heat_pump", "power_w55_in_watt": output_in_watt, **scops,
        }

        line = _translate(document).report.line(self.LINE)

        assert line is not None and line.note is not None
        if shortfall is None:
            assert "defrosting" not in line.note and "fall short" not in line.note
        else:
            assert shortfall in line.note


class TestDesignDayRatingBounds:
    """``DesignDay.rating_flow_temperature_in_celsius`` has no 52 °C floor and refuses a T_dd outside 12 to 90 °C."""

    def test_a_heat_pump_is_rated_at_the_design_day_supply_without_a_floor(self) -> None:
        """No 52 °C floor: the rating point is T_dd itself, so floor-heated houses rate at 35 °C."""
        floor_heating = DesignDay(
            8000.0,
            EmitterRating.in_watt(
                origin=EmitterOrigin.NEW_BY_MEASURE,
                package_heating_load_in_watt=8000.0,
                base_case_heating_load_in_watt=8000.0,
                room_set_temperature_in_celsius=20.0,
                emitter_type=HeatDistributionSystemType.FLOORHEATING,
                design_supply_class=DesignSupplyClass.LOW_TEMPERATURE,
            ),
            20.0,
            HeatDistributionSystemType.FLOORHEATING,
            DesignSupplyClass.LOW_TEMPERATURE,
        )

        assert floor_heating.rating_flow_temperature_in_celsius() == pytest.approx(35.0)
        assert floor_heating.supply_temperature_in_celsius() == pytest.approx(35.0)

    def test_a_derived_supply_below_the_assembly_range_is_refused(self) -> None:
        """A T_dd below the heat pump assemblies' 12 °C lower bound is rejected before it can be written."""
        design_day = DesignDay(1.0, 1e12, 11.0, HeatDistributionSystemType.RADIATOR, DesignSupplyClass.CONVENTIONAL)

        with pytest.raises(TranslatorError) as raised:
            design_day.rating_flow_temperature_in_celsius()

        assert "outside the heat pump assemblies' flow_temperature_in_celsius range [12, 90] °C" in raised.value.message
        assert design_day.supply_temperature_in_celsius() < 12.0

    def test_a_derived_supply_just_above_the_lower_bound_is_accepted(self) -> None:
        """The 12 °C assembly range lower bound admits a derived supply just above it."""
        design_day = DesignDay(1.0, 1e12, 12.0, HeatDistributionSystemType.RADIATOR, DesignSupplyClass.CONVENTIONAL)

        supply = design_day.rating_flow_temperature_in_celsius()

        assert 12.0 < supply < DesignDay.MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS + 0.1

    def test_a_derived_supply_above_the_assembly_range_is_refused(self) -> None:
        """A T_dd above 90 °C stops the translation: the heat pump must not be rated silently at the limit instead."""
        design_day = DesignDay(100_000.0, 1_000.0, 20.0, HeatDistributionSystemType.RADIATOR, DesignSupplyClass.CONVENTIONAL)

        with pytest.raises(TranslatorError) as raised:
            design_day.rating_flow_temperature_in_celsius()

        assert "outside the heat pump assemblies' flow_temperature_in_celsius range [12, 90] °C" in raised.value.message
        assert design_day.supply_temperature_in_celsius() > 90.0


class TestFloorHeatingAndBaselineAssetSizing:
    """Translator behavior with floor heating (35 °C) and untouched existing heat pumps."""

    def test_a_floor_heating_house_rates_its_heat_pump_at_35_degrees(self) -> None:
        """Without the 52 °C floor, new floor heating's T_dd of 35 °C is the heat pump's rating point."""
        system = _translate(
            _mockup(
                [
                    HEAT_PUMP_MEASURE,
                    {"id": "heat_distribution_system", "options": {"type_of_system": "surface_heating"}},
                ]
            )
        )
        package = _realized(system)
        design_line = system.report.line(DesignDay.REPORT_PATH)

        assert package[HEAT_PUMP].flow_temperature_in_celsius == pytest.approx(35.0, abs=0.05)
        assert design_line is not None and design_line.value == pytest.approx(35.0, abs=0.05)

    def test_floor_heating_chooses_the_w35_output_at_its_35_degree_rating(self) -> None:
        """At T_dd = 35 °C the W35 fiche output is nearer the rating point than W55, so it is the one written."""
        system = _translate(
            _mockup(
                [
                    {
                        "id": "heating_system",
                        "options": {
                            "type_of_system": "air_source_heat_pump",
                            "power_w35_in_watt": 14000,
                            "power_w55_in_watt": 12000,
                        },
                    },
                    {"id": "heat_distribution_system", "options": {"type_of_system": "surface_heating"}},
                ]
            )
        )
        package = _realized(system)

        assert package[HEAT_PUMP].flow_temperature_in_celsius == pytest.approx(35.0, abs=0.05)
        assert package[HEAT_PUMP].set_thermal_output_power_in_watt == pytest.approx(14000.0)
        measure_line = next(row for row in system.report.measures() if row["id"] == "heating_system")
        options = {row["name"]: row for row in measure_line["options"]}
        assert options["power_w35_in_watt"]["status"] == "approximated"
        assert options["power_w55_in_watt"]["status"] == "approximated"
        assert "nearer the 35.0 °C the heat pump is rated at" in options["power_w55_in_watt"]["note"]

    def test_an_untouched_existing_heat_pump_keeps_baseline_size_across_emitter_only_retrofit(self) -> None:
        """An untouched existing heat pump keeps identical renewal size in do-nothing and emitter-only plans (B1)."""
        base_doc = _mockup([])
        base_doc["home_inventory"]["already_performed_measures"]["heating_system"] = {
            "type_of_system": "air_source_heat_pump",
            "power_w35_in_watt": 14000,
            "power_w55_in_watt": 12000,
        }
        emitter_only_doc = copy.deepcopy(base_doc)
        emitter_only_doc["package"]["measures"] = [
            {"id": "heat_distribution_system", "options": {"type_of_system": "surface_heating"}}
        ]

        do_nothing = _translate(base_doc)
        emitter_only = _translate(emitter_only_doc)

        component = emitter_only.names.generator
        plan_hp = _realized(emitter_only)[component]
        assert plan_hp.flow_temperature_in_celsius == pytest.approx(35.0, abs=0.05)
        assert plan_hp.set_thermal_output_power_in_watt == pytest.approx(14000.0)

        assert do_nothing.economic_context is not None
        assert emitter_only.economic_context is not None
        ref_old = do_nothing.economic_context.existing_assets.find(ComponentType.HEAT_PUMP)
        plan_old = emitter_only.economic_context.existing_assets.find(ComponentType.HEAT_PUMP)
        line = emitter_only.report.line("house.heating.nominal_power_in_kw")

        assert ref_old is not None and plan_old is not None
        assert ref_old.size == pytest.approx(12.0)
        assert plan_old.size == pytest.approx(ref_old.size)
        assert line is not None and line.value == pytest.approx(12.0)
        assert "the rated output the request states, power_w55_in_watt" in (line.note or "")
        assert "costs the same with and without the package" in (line.note or "")

    def test_a_heat_pump_without_a_stated_output_is_priced_at_the_size_the_run_gives_it(self) -> None:
        """The register's size is the simulated machine's, the heating load and its margin for defrosting, not the bare load."""
        document = _mockup([])
        document["home_inventory"]["already_performed_measures"]["heating_system"] = {"type_of_system": "air_source_heat_pump"}

        system = _translate(document)

        realized = _realized(system)
        simulated_in_kw = realized[system.names.generator].set_thermal_output_power_in_watt / 1000.0
        load_in_kw = realized["HeatingCurveController"].building_heating_load_in_watt / 1000.0
        assert simulated_in_kw == pytest.approx(1.0919 * load_in_kw, rel=1e-4), "the margin at -3 °C and 58.9 °C water"
        assert system.economic_context is not None
        existing = system.economic_context.existing_assets.find(ComponentType.HEAT_PUMP)
        assert existing is not None and existing.size == pytest.approx(simulated_in_kw)
        line = system.report.line("house.heating.nominal_power_in_kw")
        assert line is not None and line.value == pytest.approx(simulated_in_kw) and "margin for defrosting" in (line.note or "")

        document["package"]["measures"] = [{"id": "heat_distribution_system", "options": {"type_of_system": "surface_heating"}}]
        with_new_emitters = _translate(document)

        plan_in_kw = _realized(with_new_emitters)[with_new_emitters.names.generator].set_thermal_output_power_in_watt / 1000.0
        assert plan_in_kw == pytest.approx(1.1133 * load_in_kw, rel=1e-3), "the plan's run sizes it at 35 °C water"
        assert with_new_emitters.economic_context is not None
        kept = with_new_emitters.economic_context.existing_assets.find(ComponentType.HEAT_PUMP)
        assert kept is not None and kept.size == pytest.approx(simulated_in_kw), "the kept machine costs the same with and without the package"

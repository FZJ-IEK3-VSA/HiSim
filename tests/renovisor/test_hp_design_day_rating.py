"""Heat-pump design-day rating tests: no 52 °C floor, 90 °C upper clamp with flag (a), and baseline asset sizing.

Bead ``hisim-renovisor-drop-52c-rating-floor-3c7r`` and owner decisions B1/B2:
- Heat pumps rate at ``min(T_dd, 90 °C)`` without the former 52 °C floor; ``T_dd < 12 °C`` or non-finite fails loudly.
- When ``T_dd > 90 °C``, the rating point is clamped to 90 °C while ``DesignDay.supply_temperature_in_celsius`` stays
  un-clamped so flag (a) (``DesignDaySupply.cannot_reach``) still fires per emitter spec D6.
- An untouched existing heat pump keeps its ``baseline_twin`` size in the economic register so its renewal cost is
  identical in the do-nothing reference and an emitter-only retrofit plan.
"""

import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping

import pytest

from hisim.loadtypes import ComponentType, DesignSupplyClass, HeatDistributionSystemType
from hisim.renovisor.apply import apply
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import RealizedTwin
from hisim.renovisor.emitters import DesignDay, DesignDaySupply, EmitterOrigin, EmitterRating
from hisim.renovisor.request import Request
from hisim.renovisor.translate import BaseFiles, TranslatedSystem, Translator
from hisim.renovisor.whitelist import TranslatorError, Whitelist

pytestmark = pytest.mark.base

BASE_FILES = Path(__file__).resolve().parents[2] / "energy_systems"
HEAT_PUMP = "MoreAdvancedHeatPumpHPLib"
HEAT_PUMP_MEASURE = {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}


def _translate(document: Mapping[str, Any]) -> TranslatedSystem:
    """Validate, apply and translate one request document."""
    whitelist = Whitelist.load()
    request = Request.parse(copy.deepcopy(dict(document)))
    applied = apply(request, request.measures, whitelist)
    return Translator(BASE_FILES, whitelist).translate(request, applied)


def _mockup(measures: List[Dict[str, Any]], country: str = "IE") -> Dict[str, Any]:
    """Return the vendored mockup with the given package and country."""
    document = copy.deepcopy(ContractFiles.request_mockup())
    document["package"]["measures"] = measures
    document["home_inventory"]["location"]["country_code"] = country
    return document


def _realized(system: TranslatedSystem) -> Dict[str, Any]:
    """Return every realized configuration of a translated twin, by component name."""
    return {name: config for name, _, config in RealizedTwin.of(system.model).components}


class TestDesignDayRatingBounds:
    """``DesignDay.rating_flow_temperature_in_celsius`` drops the 52 °C floor and clamps > 90 °C."""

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

    def test_a_derived_supply_above_90_clamps_rating_and_still_fires_flag_a(self) -> None:
        """T_dd > 90 °C clamps the HP rating to 90 °C while keeping T_dd un-clamped so flag (a) fires (D6)."""
        design_day = DesignDay(
            100_000.0, 1_000.0, 20.0, HeatDistributionSystemType.RADIATOR, DesignSupplyClass.CONVENTIONAL
        )
        unclamped_t_dd = design_day.supply_temperature_in_celsius()
        clamped_rating = design_day.rating_flow_temperature_in_celsius()

        assert unclamped_t_dd > 90.0
        assert clamped_rating == pytest.approx(DesignDay.MAXIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS)
        note = design_day.note("HeatPump.config.flow_temperature_in_celsius")
        assert f"{unclamped_t_dd:.1f} °C" in note
        assert "written as min(T_dd, 90 °C) = 90.0 °C" in note

        realized_record = SimpleNamespace(
            components={
                "HeatDistributionController": SimpleNamespace(config={}, class_path="hisim.HeatDistributionController"),
                "HeatingCurveController": SimpleNamespace(
                    config={
                        "building_heating_load_in_watt": 100_000.0,
                        "emitter_design_load_in_watt": 1_000.0,
                        "set_heating_temperature_for_building_in_celsius": 20.0,
                        "heat_distribution_system_type": "RADIATOR",
                        "emitter_design_supply_temperature_in_celsius": 70.0,
                        "emitter_design_return_temperature_in_celsius": 55.0,
                        "heating_reference_temperature_in_celsius": -7.0,
                    },
                    class_path="hisim.HeatingCurveController",
                ),
                HEAT_PUMP: SimpleNamespace(
                    config={
                        "model": "Generic",
                        "group_id": 1,
                        "heating_reference_temperature_in_celsius": -7.0,
                        "flow_temperature_in_celsius": clamped_rating,
                        "set_thermal_output_power_in_watt": 100_000.0,
                    },
                    class_path=f"hisim.components.more_advanced_heat_pump.heat_pump.{HEAT_PUMP}",
                ),
            }
        )
        flag_a = DesignDaySupply.of_realized(realized_record, HEAT_PUMP)

        assert flag_a is not None
        assert flag_a.required_supply_temperature_in_celsius == pytest.approx(unclamped_t_dd)
        assert flag_a.required_supply_temperature_in_celsius > 90.0
        assert flag_a.maximal_supply_temperature_in_celsius == pytest.approx(75.0)
        assert flag_a.cannot_reach() is True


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

        component = BaseFiles.generator_component(emitter_only.base_file_name)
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

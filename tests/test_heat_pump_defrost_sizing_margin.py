"""Tests for the defrost margin an air/water heat pump is sized with.

- ``AirSourceDefrost.integrated_capacity_factor`` is the share of its rated heat a machine delivers over whole frosting
  cycles: below 1 where frost grows and 1 where it does not. A calculation by hand checks it.
- ``AirSourceDefrost.defrost_sizing_margin`` is its inverse for air/water machines (groups 1 and 4) and 1 for all others.
- A machine sized by the law delivers the building's heating load in the simulated component while it defrosts, and one
  sized to the bare load falls short.
- A stated power is left alone, and ``realized.audit.yaml`` records every input of the law.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Dict

import pytest

from hisim.components.more_advanced_heat_pump.defrost import AirSourceDefrost
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig
from hisim.config import SizingContext, concrete
from hisim.energy_system.audit import build_audit
from hisim.energy_system.executor import build_energy_system
from hisim.simulationparameters import SimulationParameters
from tests.part_load_rigs import AllInputsRig

pytestmark = pytest.mark.base

REPO_ROOT = Path(__file__).resolve().parent.parent
AACHEN_TWIN_YAML = REPO_ROOT / "energy_systems" / "household_heatpump_building_sizer.composed.energy_system.yaml"


def _step_heat_pump_at_full_load(
    *,
    config: MoreAdvancedHeatPumpHPLibConfig,
    outdoor_temperature_in_celsius: float,
    relative_humidity_in_percent: float,
    return_temperature_in_celsius: float,
    supply_set_temperature_in_celsius: float,
    seconds_per_timestep: int = 900,
    steps: int = 4,
) -> float:
    """Step a single heat pump at steady full load and return mean net space-heating thermal power, in W."""
    heat_pump = MoreAdvancedHeatPumpHPLib(
        config=config,
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep),
    )
    # Bypass startup ramp so steady full-load capacity is measured cleanly.
    heat_pump.state.on_off_previous = 1
    heat_pump.state.published_on_off_previous = 1
    heat_pump.state.time_on_heating = 600
    heat_pump.state.published_time_on_heating = 600

    values: Dict[str, float] = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: outdoor_temperature_in_celsius,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: outdoor_temperature_in_celsius,
        MoreAdvancedHeatPumpHPLib.TemperatureOutsideInCelsius: outdoor_temperature_in_celsius,
        MoreAdvancedHeatPumpHPLib.RelativeHumidityOutsideInPercent: relative_humidity_in_percent,
        MoreAdvancedHeatPumpHPLib.PressureOutsideInPascal: AirSourceDefrost.STANDARD_ATMOSPHERIC_PRESSURE_IN_PASCAL,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: return_temperature_in_celsius,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: supply_set_temperature_in_celsius,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius: supply_set_temperature_in_celsius,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
        MoreAdvancedHeatPumpHPLib.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: return_temperature_in_celsius,
    }
    stsv, fakes = AllInputsRig.build(heat_pump)
    total_thermal_power_in_watt = 0.0
    for timestep in range(steps):
        heat_pump.i_save_state()
        outputs = AllInputsRig.step(heat_pump, stsv, fakes, values, timestep=timestep)
        total_thermal_power_in_watt += outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH]
    return total_thermal_power_in_watt / steps


class TestDefrostSizingMarginFormula:
    """The capacity factor at the design point and the margin that follows from it."""

    def test_the_capacity_factor_follows_a_calculation_by_hand(self) -> None:
        """At -7 °C and 52 °C water: every step of the cycle from the published correlations, with their numbers written out."""
        coil_temperature_in_celsius = 0.82 * -7.0 - 8.589
        vapour_pressure_in_pascal = 0.84 * 610.94 * math.exp(17.625 * -7.0 / (243.04 - 7.0))
        coil_pressure_in_pascal = 610.94 * math.exp(17.625 * coil_temperature_in_celsius / (243.04 + coil_temperature_in_celsius))
        difference_in_kg_per_kg = 0.622 * (
            vapour_pressure_in_pascal / (101325.0 - vapour_pressure_in_pascal) - coil_pressure_in_pascal / (101325.0 - coil_pressure_in_pascal)
        )
        assert difference_in_kg_per_kg == pytest.approx(6.28e-4, rel=1e-3)

        cop = 0.451 * (52.0 + 273.15) / (52.0 + 7.0 + 4.45)
        evaporator_load_ratio = (0.99 - 1.0 / cop) / 0.73
        defrost_share = 1.0230 / (1.0 + 0.01446 / (difference_in_kg_per_kg * evaporator_load_ratio))
        assert defrost_share == pytest.approx(0.0328, rel=2e-3)

        coil_heat_in_joule_per_rated_watt = 2.5e-4 * (333500.0 - 2100.0 * coil_temperature_in_celsius) / 0.7
        reverse_cycle_cop = 0.451 * 273.15 / (12.0 + 4.45)
        drawn_heat_per_rated_watt = coil_heat_in_joule_per_rated_watt / 180.0 * (1.0 - 1.0 / reverse_cycle_cop)
        expected = (1.0 - defrost_share) * 0.99 - defrost_share * drawn_heat_per_rated_watt

        assert expected == pytest.approx(0.9370, abs=5e-5)
        assert AirSourceDefrost.integrated_capacity_factor(
            outdoor_temperature_in_celsius=-7.0, flow_temperature_in_celsius=52.0
        ) == pytest.approx(expected, rel=1e-3)

    @pytest.mark.parametrize("group_id", [1, 4])
    @pytest.mark.parametrize(
        ("t_design_c", "t_flow_c", "expected_margin"),
        [
            (-7.0, 52.0, 1.06725),  # Aachen design point
            (-3.0, 45.0, 1.10387),  # Dublin RenoVisor mockup design point
            (2.0, 35.0, 1.18128),  # EN 14511 A2/W35 calibration point
        ],
    )
    def test_an_air_water_machine_gets_a_margin_where_frost_grows(
        self, group_id: int, t_design_c: float, t_flow_c: float, expected_margin: float
    ) -> None:
        """The recorded margins of three rating points, for both air/water groups."""
        margin = AirSourceDefrost.defrost_sizing_margin(
            group_id=group_id,
            heating_reference_temperature_in_celsius=t_design_c,
            flow_temperature_in_celsius=t_flow_c,
        )
        assert margin == pytest.approx(expected_margin, abs=1e-5)

    @pytest.mark.parametrize("group_id", [2, 3, 5, 6])
    def test_a_brine_or_water_machine_gets_none(self, group_id: int) -> None:
        """Their sources do not frost, however cold the design temperature is."""
        margin = AirSourceDefrost.defrost_sizing_margin(
            group_id=group_id, heating_reference_temperature_in_celsius=-7.0, flow_temperature_in_celsius=52.0
        )
        assert margin == 1.0

    @pytest.mark.parametrize("t_design_c", [5.0, 12.0, -39.0])
    def test_no_margin_where_no_frost_grows(self, t_design_c: float) -> None:
        """From the 5 °C cut-off on, and in air so cold that the coil stays above its dew point."""
        assert AirSourceDefrost.integrated_capacity_factor(outdoor_temperature_in_celsius=t_design_c, flow_temperature_in_celsius=52.0) == 1.0

    @pytest.mark.parametrize(
        ("t_design_c", "t_flow_c"), [(math.nan, 52.0), (-7.0, math.nan), (-7.0, math.inf), (-273.15, 52.0), (-7.0, -7.0), (-7.0, -300.0)]
    )
    def test_an_impossible_design_point_is_refused(self, t_design_c: float, t_flow_c: float) -> None:
        """Temperatures that are not finite, impossible air and water no warmer than the air have no margin."""
        with pytest.raises(ValueError, match="design point"):
            AirSourceDefrost.integrated_capacity_factor(outdoor_temperature_in_celsius=t_design_c, flow_temperature_in_celsius=t_flow_c)


class TestTheSizedMachine:
    """What the sizing law gives a configuration, and what the simulated machine delivers with it."""

    @staticmethod
    def resolved(heating_load_in_watt: float, t_design_c: float, t_flow_c: float, **stated: object) -> MoreAdvancedHeatPumpHPLibConfig:
        """Return the air/water preset with the given fields stated, resolved for a house at its design temperature."""
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
        config.flow_temperature_in_celsius = t_flow_c
        for name, value in stated.items():
            setattr(config, name, value)
        return config.resolve(
            SizingContext(heating_load_in_watt=heating_load_in_watt, heating_reference_temperature_in_celsius=t_design_c)
        )

    @staticmethod
    def delivered_in_watt(config: MoreAdvancedHeatPumpHPLibConfig, *, seconds_per_timestep: int, steps: int) -> float:
        """Return the mean heat of the machine at full load at its own rating point, in W."""
        t_flow_c = config.flow_temperature_in_celsius
        return _step_heat_pump_at_full_load(
            config=config,
            outdoor_temperature_in_celsius=float(concrete(config.heating_reference_temperature_in_celsius)),
            relative_humidity_in_percent=AirSourceDefrost.DESIGN_RELATIVE_HUMIDITY_IN_PERCENT,
            # 5 K below the flow temperature, the lift of the nominal flow, so full load runs at the rated outlet.
            return_temperature_in_celsius=t_flow_c - 5.0,
            supply_set_temperature_in_celsius=t_flow_c,
            seconds_per_timestep=seconds_per_timestep,
            steps=steps,
        )

    @pytest.mark.parametrize(
        ("heating_load_in_watt", "t_design_c", "t_flow_c"), [(8000.0, -7.0, 52.0), (11438.84, -3.0, 45.0), (6000.0, 2.0, 35.0)]
    )
    @pytest.mark.parametrize(("seconds_per_timestep", "steps", "tolerance"), [(900, 4, 1e-4), (60, 1440, 5e-3)])
    def test_it_covers_the_heating_load_while_it_defrosts(
        self, heating_load_in_watt: float, t_design_c: float, t_flow_c: float, seconds_per_timestep: int, steps: int, tolerance: float
    ) -> None:
        """At 900 s the law and the machine share one model; at 60 s a day of single defrosts gives the load within 0.5 %."""
        sized = self.resolved(heating_load_in_watt, t_design_c, t_flow_c)

        assert self.delivered_in_watt(sized, seconds_per_timestep=seconds_per_timestep, steps=steps) == pytest.approx(heating_load_in_watt, rel=tolerance)

    def test_a_machine_rated_at_the_bare_load_falls_short(self) -> None:
        """Without the margin the machine delivers 7496 of the 8000 W the house needs at -7 °C."""
        bare = self.resolved(8000.0, -7.0, 52.0, set_thermal_output_power_in_watt=8000.0)

        assert concrete(bare.set_thermal_output_power_in_watt) == 8000.0, "a stated power is not enlarged"
        assert self.delivered_in_watt(bare, seconds_per_timestep=900, steps=4) == pytest.approx(7496.0, abs=1.0)

    def test_a_brine_machine_is_rated_at_the_load(self) -> None:
        """A brine/water configuration (group 2) gets the building's heating load itself."""
        assert concrete(self.resolved(9500.0, -7.0, 52.0, group_id=2).set_thermal_output_power_in_watt) == 9500.0

    def test_the_audit_records_every_input_of_the_law(self, tmp_path: Path) -> None:
        """The Aachen twin: 7727 W of heating load, group 1, -7 °C and 52 °C give 8247 W in ``realized.audit.yaml``."""
        es_copy = tmp_path / "aachen_predefined.energy_system.yaml"
        es_copy.write_text(
            AACHEN_TWIN_YAML.read_text(encoding="utf-8").replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"),
            encoding="utf-8",
        )
        params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
        params.result_directory = str(tmp_path / "results")
        audit_doc = build_audit(build_energy_system(es_copy, params)).to_document()

        hp_sized = {entry["field"]: entry for entry in audit_doc["components"]["heating-HeatPump"]["sized_fields"]}
        hp_power = hp_sized["set_thermal_output_power_in_watt"]
        assert dict(hp_power["inputs"]) == {
            "Building.heating_load_in_watt": pytest.approx(7727.0, abs=0.1),
            "self.group_id": 1,
            "self.heating_reference_temperature_in_celsius": -7.0,
            "self.flow_temperature_in_celsius": 52.0,
        }
        assert hp_power["value"] == pytest.approx(8246.7, abs=0.1)
        assert "Building.heating_load_in_watt" in audit_doc["computed_facts"]

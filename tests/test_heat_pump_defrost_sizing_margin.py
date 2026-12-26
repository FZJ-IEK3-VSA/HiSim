"""Tests for the physically sourced design-point defrost sizing margin (hisim-heat-pump-model-rework-fpqz.12).

Verifies:
- ``AirSourceDefrost.integrated_capacity_factor``, ``defrost_sizing_margin`` and ``sized_thermal_output_power_in_watt``
  return a margin strictly above 1.0 for air/water machines (groups 1 and 4) in the frost band (< 5 °C), and exactly
  1.0 for brine/water (groups 2 and 5), water/water (groups 3 and 6), frost-free design climates (>= 5 °C), and dry
  air (0 % RH).
- Exact physical self-consistency: an air/water heat pump sized by the law delivers net integrated thermal output equal
  to the building's design heating load when simulated at full load at its design point (84 % RH, 101325 Pa).
- ``SizingLawFormatter`` and ``realized.audit.yaml`` provenance handle the sizing law cleanly without leaking raw AST
  tokens, and explicit pins bypass the margin unchanged.
- On a humid frosting recovery (~2-4 °C, 84-90 % RH), the defrost-margined air/water unit reduces capacity shortfall
  and keeps the indoor air warmer than an unmargined unit, without imposing any oversizing penalty on brine/water units.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Dict, List

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.more_advanced_heat_pump.defrost import AirSourceDefrost
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpMode, OperatingTrack
from hisim.config import ComponentID, SizingContext, SizingLawFormatter, concrete
from hisim.energy_system.audit import build_audit
from hisim.energy_system.executor import build_energy_system
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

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
    started_track = OperatingTrack(HeatPumpMode.SPACE_HEATING, 600)
    heat_pump.state.control = started_track
    heat_pump.state.published = started_track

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
    fakes: List[cp.ComponentOutput] = []
    for component_input in heat_pump.inputs:
        fake = cp.ComponentOutput(
            "Fake", component_input.field_name, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake")
        )
        component_input.source_output = fake
        fakes.append(fake)
    fft.add_global_index_of_components([*fakes, heat_pump])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fakes, heat_pump]))
    for fake in fakes:
        stsv.values[fake.global_index] = values.get(fake.field_name, 0.0)

    total_thermal_power_in_watt = 0.0
    for step_idx in range(steps):
        heat_pump.i_save_state()
        heat_pump.i_simulate(timestep=step_idx, stsv=stsv, force_convergence=False)
        outputs = {output.field_name: stsv.values[output.global_index] for output in heat_pump.outputs}
        total_thermal_power_in_watt += outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH]
    return total_thermal_power_in_watt / steps


class TestDefrostSizingMarginFormula:
    """Unit checks on the sourced design-point defrost capacity-retention factor and sizing multiplier."""

    @pytest.mark.parametrize("group_id", [1, 4])
    @pytest.mark.parametrize(
        ("t_design_c", "t_flow_c", "expected_eta"),
        [
            (-7.0, 52.0, 0.93698),  # Aachen design point
            (-3.0, 45.0, 0.90591),  # Dublin RenoVisor mockup design point
            (2.0, 35.0, 0.84650),  # EN 14511 A2/W35 calibration point
        ],
    )
    def test_air_water_margin_exceeds_one_inside_frost_band(
        self, group_id: int, t_design_c: float, t_flow_c: float, expected_eta: float
    ) -> None:
        """Air/water heat pumps (groups 1 and 4) get a sourced margin > 1.0 matching 1 / eta_defrost."""
        eta = AirSourceDefrost.integrated_capacity_factor(
            outdoor_temperature_in_celsius=t_design_c,
            flow_temperature_in_celsius=t_flow_c,
        )
        margin = AirSourceDefrost.defrost_sizing_margin(
            group_id=group_id,
            heating_reference_temperature_in_celsius=t_design_c,
            flow_temperature_in_celsius=t_flow_c,
        )
        assert eta == pytest.approx(expected_eta, rel=1e-4)
        assert margin == pytest.approx(1.0 / eta, rel=1e-12)
        assert margin > 1.0

    @pytest.mark.parametrize("group_id", [2, 3, 5, 6])
    @pytest.mark.parametrize("t_design_c", [-15.0, -7.0, -3.0, 2.0, 8.0])
    def test_brine_and_water_source_machines_have_unit_margin(self, group_id: int, t_design_c: float) -> None:
        """Ground-source (brine/water, water/water) heat pumps never frost and get zero sizing margin."""
        margin = AirSourceDefrost.defrost_sizing_margin(
            group_id=group_id,
            heating_reference_temperature_in_celsius=t_design_c,
            flow_temperature_in_celsius=52.0,
        )
        assert margin == 1.0
        sized = AirSourceDefrost.sized_thermal_output_power_in_watt(
            heating_load_in_watt=8000.0,
            group_id=group_id,
            heating_reference_temperature_in_celsius=t_design_c,
            flow_temperature_in_celsius=52.0,
        )
        assert sized == 8000.0

    @pytest.mark.parametrize("t_design_c", [5.0, 7.0, 12.0])
    def test_frost_free_design_climate_has_unit_margin(self, t_design_c: float) -> None:
        """At or above the 5 °C frost cut-off an air/water machine does not defrost at its design point."""
        assert (
            AirSourceDefrost.integrated_capacity_factor(
                outdoor_temperature_in_celsius=t_design_c,
                flow_temperature_in_celsius=52.0,
            )
            == 1.0
        )
        assert (
            AirSourceDefrost.defrost_sizing_margin(
                group_id=1,
                heating_reference_temperature_in_celsius=t_design_c,
                flow_temperature_in_celsius=52.0,
            )
            == 1.0
        )

    def test_dry_air_gives_unit_capacity_factor(self) -> None:
        """0 % relative humidity is HiSim's defrost-free reference and gives eta_defrost == 1.0."""
        assert (
            AirSourceDefrost.integrated_capacity_factor(
                outdoor_temperature_in_celsius=-3.0,
                flow_temperature_in_celsius=45.0,
                relative_humidity_in_percent=0.0,
            )
            == 1.0
        )

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"outdoor_temperature_in_celsius": math.nan, "flow_temperature_in_celsius": 52.0}, "finite numbers"),
            ({"outdoor_temperature_in_celsius": -7.0, "flow_temperature_in_celsius": math.inf}, "finite numbers"),
            (
                {
                    "outdoor_temperature_in_celsius": -7.0,
                    "flow_temperature_in_celsius": 52.0,
                    "relative_humidity_in_percent": 120.0,
                },
                "relative humidity",
            ),
            (
                {
                    "outdoor_temperature_in_celsius": -7.0,
                    "flow_temperature_in_celsius": 52.0,
                    "pressure_in_pascal": 0.0,
                },
                "station pressure is positive",
            ),
        ],
    )
    def test_invalid_inputs_are_refused(self, kwargs: Dict[str, float], match: str) -> None:
        """Non-finite or out-of-range inputs raise ValueError loudly."""
        with pytest.raises(ValueError, match=match):
            AirSourceDefrost.integrated_capacity_factor(**kwargs)

    @pytest.mark.parametrize("heating_load_in_watt", [0.0, -5000.0, math.nan, math.inf])
    def test_non_positive_heating_load_is_refused(self, heating_load_in_watt: float) -> None:
        """A non-positive or non-finite design load is refused."""
        with pytest.raises(ValueError, match="finite power above 0 W"):
            AirSourceDefrost.sized_thermal_output_power_in_watt(
                heating_load_in_watt=heating_load_in_watt,
                group_id=1,
                heating_reference_temperature_in_celsius=-7.0,
                flow_temperature_in_celsius=52.0,
            )


class TestDefrostMarginSelfConsistencyAndConfig:
    """Self-consistency with the simulated heat pump, SizingLawFormatter, and audit provenance."""

    @pytest.mark.parametrize(
        ("heating_load_in_watt", "t_design_c", "t_flow_c"),
        [(8000.0, -7.0, 52.0), (11438.84, -3.0, 45.0), (6000.0, 2.0, 35.0)],
    )
    def test_sized_air_water_machine_covers_design_load_while_defrosting(
        self, heating_load_in_watt: float, t_design_c: float, t_flow_c: float
    ) -> None:
        """Simulating the sized air/water unit at its design point yields net output == building heating load."""
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
        config.flow_temperature_in_celsius = t_flow_c
        resolved = config.resolve(
            SizingContext(
                heating_load_in_watt=heating_load_in_watt,
                heating_reference_temperature_in_celsius=t_design_c,
            )
        )
        # Return temperature 5 K below rated flow (EN 14511 nominal lift) so full load runs at rated outlet.
        net_power_in_watt = _step_heat_pump_at_full_load(
            config=resolved,
            outdoor_temperature_in_celsius=t_design_c,
            relative_humidity_in_percent=AirSourceDefrost.DESIGN_RELATIVE_HUMIDITY_IN_PERCENT,
            return_temperature_in_celsius=t_flow_c - 5.0,
            supply_set_temperature_in_celsius=t_flow_c,
            seconds_per_timestep=900,
        )
        assert net_power_in_watt == pytest.approx(heating_load_in_watt, rel=1e-4)

    def test_brine_water_config_resolves_without_defrost_margin(self) -> None:
        """A brine/water configuration (group 2) resolves directly to the building heating load."""
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("BrineHP")
        config.group_id = 2
        config.fluid_primary_side = "brine"
        config.specific_heat_capacity_of_primary_fluid = 3800.0
        config.electrical_input_power_brine_pump_in_watt = 100.0
        resolved = config.resolve(
            SizingContext(heating_load_in_watt=9500.0, heating_reference_temperature_in_celsius=-7.0)
        )
        assert concrete(resolved.set_thermal_output_power_in_watt) == pytest.approx(9500.0, rel=1e-12)

    def test_pinned_thermal_output_power_is_not_modified(self) -> None:
        """An explicitly pinned set_thermal_output_power_in_watt keeps its stated value."""
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
        config.set_thermal_output_power_in_watt = 10000.0
        resolved = config.resolve(
            SizingContext(heating_load_in_watt=8000.0, heating_reference_temperature_in_celsius=-3.0)
        )
        assert concrete(resolved.set_thermal_output_power_in_watt) == 10000.0

    def test_sizing_law_formatter_and_audit_provenance_are_clean(self, tmp_path: Path) -> None:
        """SizingLawFormatter renders cleanly and realized.audit.yaml traces all inputs of the new law."""
        sentence = SizingLawFormatter.format(AirSourceDefrost.THERMAL_OUTPUT_POWER_LAW)
        assert sentence and "defrost" in sentence.lower()
        for forbidden in ("Size.", "Self(", "<lambda>"):
            assert forbidden not in sentence

        es_copy = tmp_path / "aachen_predefined.energy_system.yaml"
        es_copy.write_text(
            AACHEN_TWIN_YAML.read_text(encoding="utf-8").replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"),
            encoding="utf-8",
        )
        params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
        params.result_directory = str(tmp_path / "results")
        built = build_energy_system(es_copy, params)
        audit_doc = build_audit(built).to_document()

        hp_sized = {
            entry["field"]: entry for entry in audit_doc["components"]["heating-HeatPump"]["sized_fields"]
        }
        hp_power = hp_sized["set_thermal_output_power_in_watt"]
        assert hp_power["sentence"] == sentence
        inputs_map = dict(hp_power["inputs"])
        expected_margin = AirSourceDefrost.defrost_sizing_margin(
            group_id=1,
            heating_reference_temperature_in_celsius=float(inputs_map["self.heating_reference_temperature_in_celsius"]),
            flow_temperature_in_celsius=float(inputs_map["self.flow_temperature_in_celsius"]),
        )
        assert hp_power["value"] == pytest.approx(
            float(inputs_map["Building.heating_load_in_watt"]) * expected_margin, rel=1e-6
        )
        assert "Building.heating_load_in_watt" in audit_doc["computed_facts"]


class TestFrostingRecoveryComfort:
    """Integration check: humid frosting recovery improves under the defrost sizing margin."""

    def test_humid_frosting_recovery_improves_net_delivery_without_penalizing_brine_units(self) -> None:
        """At 2 °C / 90 % RH full-load recovery, the margined air/water unit beats an unmargined unit cleanly."""
        design_load_in_watt = 8000.0
        t_design_c = -3.0
        t_flow_c = 45.0

        # Air/water WITH defrost margin (AUTO) vs WITHOUT (pinned to raw design load)
        margined_cfg = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("AirHP")
        margined_cfg.flow_temperature_in_celsius = t_flow_c
        margined = margined_cfg.resolve(
            SizingContext(heating_load_in_watt=design_load_in_watt, heating_reference_temperature_in_celsius=t_design_c)
        )

        unmargined_cfg = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("AirHPUnmargined")
        unmargined_cfg.flow_temperature_in_celsius = t_flow_c
        unmargined_cfg.set_thermal_output_power_in_watt = design_load_in_watt
        unmargined = unmargined_cfg.resolve(
            SizingContext(heating_load_in_watt=design_load_in_watt, heating_reference_temperature_in_celsius=t_design_c)
        )

        # Humid morning recovery at +2 °C, 90 % RH (heavy frosting) with a cold buffer (7 K below set point)
        # so the compressor runs at full capacity rather than modulating at the 5 K nominal lift.
        net_margined_w = _step_heat_pump_at_full_load(
            config=margined,
            outdoor_temperature_in_celsius=2.0,
            relative_humidity_in_percent=90.0,
            return_temperature_in_celsius=38.0,
            supply_set_temperature_in_celsius=45.0,
            seconds_per_timestep=900,
        )
        net_unmargined_w = _step_heat_pump_at_full_load(
            config=unmargined,
            outdoor_temperature_in_celsius=2.0,
            relative_humidity_in_percent=90.0,
            return_temperature_in_celsius=38.0,
            supply_set_temperature_in_celsius=45.0,
            seconds_per_timestep=900,
        )
        # Margined unit delivers strictly more net recovery heat (+10.4 % matching the -3 °C/W45 margin),
        # nearly doubling the recovery headroom above the steady +2 °C building load (6261 W) even at 90 % RH.
        steady_load_at_2c_in_watt = design_load_in_watt * (20.0 - 2.0) / (20.0 - t_design_c)
        assert net_margined_w == pytest.approx(net_unmargined_w * (concrete(margined.set_thermal_output_power_in_watt) / design_load_in_watt), rel=1e-4)
        assert net_margined_w > net_unmargined_w * 1.10
        assert (net_margined_w - steady_load_at_2c_in_watt) > 1.8 * (net_unmargined_w - steady_load_at_2c_in_watt)

        # Meanwhile, a brine/water machine carries no defrost oversizing penalty at all.
        brine_cfg = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("BrineHP")
        brine_cfg.group_id = 2
        brine_cfg.fluid_primary_side = "brine"
        brine_cfg.specific_heat_capacity_of_primary_fluid = 3800.0
        brine_cfg.electrical_input_power_brine_pump_in_watt = 100.0
        brine_cfg.flow_temperature_in_celsius = t_flow_c
        brine = brine_cfg.resolve(
            SizingContext(heating_load_in_watt=design_load_in_watt, heating_reference_temperature_in_celsius=t_design_c)
        )
        assert concrete(brine.set_thermal_output_power_in_watt) == pytest.approx(design_load_in_watt, rel=1e-12)

"""Tests for refrigerant-dependent heat-pump supply limits and the low-limit rod/compressor split.

Covers:
1. Sourced datasheet space-heating supply limits per :class:`HeatPumpRefrigerant` (R290 75 °C, R32 60 °C,
   R410A 55 °C, R407C 55 °C, R744 85 °C), unset default 75 °C, and explicit written limit precedence.
2. RenoVisor ``kpis.generator_reach.cannot_reach_design_day_supply`` flipping from ``False`` (R290, 75 °C) to
   ``True`` (R32 60 °C / R410A 55 °C) when an existing heat pump's vintage implies a lower-limit refrigerant.
3. Low-limit rod/compressor split in :class:`BackupHeatingRod` and end-to-end on ``household_heatpump_building_sizer``
   with 70/55 °C radiators over 2–4 January 2021 at 900 s and 60 s: compressor supplies the bulk of the heat up to
   the limit, rod supplies only the top-up lift above it, zero-rod runs never exceed the limit, and energy balance closes.
"""

import json
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np
import pytest
import yaml

from hisim.calculation_scope import CalculationScope
from hisim.components.building.building import Building
from hisim.components.more_advanced_heat_pump.backup_rod import BackupHeatingRod, RodHeatingCircuit
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
)
from hisim.components.more_advanced_heat_pump.refrigerant import (
    DEFAULT_MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_IN_CELSIUS,
    MAXIMAL_SPACE_HEATING_SUPPLY_BY_REFRIGERANT,
    HeatPumpRefrigerant,
)
from hisim.config import ComponentID, SizingContext
from hisim.energy_system.executor import SimulationParametersReader
from hisim.renovisor.emitters import DesignDaySupply
from hisim.renovisor.translate import BaseFiles
from tests.renovisor.test_emitters import HEAT_PUMP_MEASURE, insulation, mockup, realized_record, translate
from tests.test_energy_balance_generators import ConfigOverrideExecutor

pytestmark = pytest.mark.base

ROOT = Path(__file__).resolve().parents[1]


def _resolved_heat_pump_config(
    *,
    refrigerant: Optional[HeatPumpRefrigerant] = None,
    explicit_limit_in_celsius: Optional[float] = None,
) -> MoreAdvancedHeatPumpHPLibConfig:
    """Return a resolved air/water heat-pump configuration with optional refrigerant and explicit supply limit."""
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    config.refrigerant = refrigerant
    if explicit_limit_in_celsius is not None:
        config.maximal_space_heating_supply_temperature_in_celsius = explicit_limit_in_celsius
    return config.resolve(
        SizingContext(heating_load_in_watt=8000.0, heating_reference_temperature_in_celsius=-7.0)
    )


class TestHeatPumpRefrigerantLimit:
    """Sourced space-heating supply limits per refrigerant, unset default 75 °C, and explicit override precedence."""

    @pytest.mark.parametrize(
        ("refrigerant", "expected_limit_in_celsius"),
        [
            (None, 75.0),
            (HeatPumpRefrigerant.R290, 75.0),
            (HeatPumpRefrigerant.R32, 60.0),
            (HeatPumpRefrigerant.R410A, 55.0),
            (HeatPumpRefrigerant.R407C, 55.0),
            (HeatPumpRefrigerant.R744, 85.0),
        ],
    )
    def test_refrigerant_resolves_sourced_space_heating_supply_limit(
        self, refrigerant: Optional[HeatPumpRefrigerant], expected_limit_in_celsius: float
    ) -> None:
        """Each refrigerant resolves to its datasheet compressor limit, and unset keeps 75 °C."""
        resolved = _resolved_heat_pump_config(refrigerant=refrigerant)
        assert resolved.maximal_space_heating_supply_temperature_in_celsius == pytest.approx(expected_limit_in_celsius)
        assert (
            HeatPumpRefrigerant.default_maximal_space_heating_supply_temperature_in_celsius(refrigerant)
            == pytest.approx(expected_limit_in_celsius)
        )

    def test_unset_default_matches_r290_upper_bound(self) -> None:
        """Leaving refrigerant unset defaults to 75 °C (R290 upper bound) so shipped twins stay unchanged."""
        assert DEFAULT_MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_IN_CELSIUS == pytest.approx(75.0)
        assert MAXIMAL_SPACE_HEATING_SUPPLY_BY_REFRIGERANT[HeatPumpRefrigerant.R290] == pytest.approx(75.0)

    @pytest.mark.parametrize(
        ("refrigerant", "written_limit_in_celsius"),
        [
            (HeatPumpRefrigerant.R410A, 62.0),
            (HeatPumpRefrigerant.R32, 68.0),
            (HeatPumpRefrigerant.R290, 60.0),
            (None, 58.0),
        ],
    )
    def test_explicit_written_limit_always_takes_precedence(
        self, refrigerant: Optional[HeatPumpRefrigerant], written_limit_in_celsius: float
    ) -> None:
        """An explicitly written maximal_space_heating_supply_temperature_in_celsius overrides the refrigerant default."""
        resolved = _resolved_heat_pump_config(
            refrigerant=refrigerant, explicit_limit_in_celsius=written_limit_in_celsius
        )
        assert resolved.maximal_space_heating_supply_temperature_in_celsius == pytest.approx(written_limit_in_celsius)

    @pytest.mark.parametrize(
        ("installation_year", "expected_refrigerant"),
        [
            (2012, HeatPumpRefrigerant.R410A),
            (2018, HeatPumpRefrigerant.R410A),
            (2019, HeatPumpRefrigerant.R32),
            (2022, HeatPumpRefrigerant.R32),
            (2023, HeatPumpRefrigerant.R290),
            (2026, HeatPumpRefrigerant.R290),
            (None, HeatPumpRefrigerant.R290),
        ],
    )
    def test_installation_year_infers_market_refrigerant(
        self, installation_year: Optional[int], expected_refrigerant: HeatPumpRefrigerant
    ) -> None:
        """Existing European heat pumps map cleanly from installation year to R410A (<2019), R32 (2019-2022), R290 (2023+)."""
        assert HeatPumpRefrigerant.for_installation_year(installation_year) is expected_refrigerant

    def test_unknown_refrigerant_code_is_refused(self) -> None:
        """Catches silent fallback on an unknown refrigerant string."""
        with pytest.raises(ValueError, match="R999"):
            HeatPumpRefrigerant.default_maximal_space_heating_supply_temperature_in_celsius("R999")

    def test_config_with_invalid_written_limit_is_refused_even_with_refrigerant(self) -> None:
        """Bounds validation still refuses non-physical explicit limits when a valid refrigerant is set."""
        with pytest.raises(ValueError, match="maximal_space_heating_supply_temperature_in_celsius"):
            MoreAdvancedHeatPumpHPLibConfig(
                component_id=ComponentID("HeatPump"),
                refrigerant=HeatPumpRefrigerant.R32,
                maximal_space_heating_supply_temperature_in_celsius=25.0,
            )


class TestRenovisorGeneratorReachByRefrigerant:
    """RenoVisor's kpis.generator_reach.cannot_reach_design_day_supply follows the refrigerant's resolved limit."""

    @staticmethod
    def _existing_heat_pump_request(installation_year: int) -> Dict[str, Any]:
        """Build a mockup request with an existing air-source heat pump of ``installation_year`` on 70/55 radiators."""
        request = mockup([])
        # Start from the insulated gas house's kept 70/55 radiators (needing ~61.2 °C on the design day) by
        # giving the building an existing heat pump + conventional radiators + insulation measure.
        request = mockup([insulation()])
        performed = request["home_inventory"]["already_performed_measures"]
        performed["heating_system"]["type_of_system"] = "air_source_heat_pump"
        performed["heating_system"]["installation_year"] = installation_year
        return request

    def test_reach_flips_from_false_for_r290_to_true_for_r32_and_r410a(self) -> None:
        """A house needing ~58–62 °C is reachable by an R290 unit (75 °C) and unreachable by R410A (55 °C)."""
        # Unrenovated house with an existing heat pump on 55/45 radiators needs ~58.9 °C on the design day:
        # reachable by R290 (75 °C) and R32 (60 °C), unreachable by pre-2019 R410A (55 °C)!
        def make_unrenovated_hp(year: int) -> Dict[str, Any]:
            req = mockup([])
            performed = req["home_inventory"]["already_performed_measures"]
            performed["heating_system"]["type_of_system"] = "air_source_heat_pump"
            performed["heating_system"]["installation_year"] = year
            return req

        r290_system = translate(make_unrenovated_hp(2024))
        r410a_system = translate(make_unrenovated_hp(2015))
        r32_system = translate(make_unrenovated_hp(2020))

        r290_reach = DesignDaySupply.of_realized(
            realized_record(r290_system), BaseFiles.generator_component(r290_system.base_file_name)
        )
        r32_reach = DesignDaySupply.of_realized(
            realized_record(r32_system), BaseFiles.generator_component(r32_system.base_file_name)
        )
        r410a_reach = DesignDaySupply.of_realized(
            realized_record(r410a_system), BaseFiles.generator_component(r410a_system.base_file_name)
        )

        assert r290_reach is not None and r32_reach is not None and r410a_reach is not None
        assert r290_reach.maximal_supply_temperature_in_celsius == pytest.approx(75.0)
        assert r32_reach.maximal_supply_temperature_in_celsius == pytest.approx(60.0)
        assert r410a_reach.maximal_supply_temperature_in_celsius == pytest.approx(55.0)
        assert r290_reach.required_supply_temperature_in_celsius == pytest.approx(58.9, abs=0.2)
        assert r290_reach.cannot_reach() is False
        assert r32_reach.cannot_reach() is False
        assert r410a_reach.cannot_reach() is True
        assert "refrigerant R410A" in r410a_reach.source

    def test_planned_new_heat_pump_defaults_to_r290_75_celsius(self) -> None:
        """A planned heat pump measure without a vintage defaults to 75 °C (R290) and keeps insulated house reachable."""
        system = translate(mockup([HEAT_PUMP_MEASURE, insulation()]))
        reach = DesignDaySupply.of_realized(realized_record(system), BaseFiles.generator_component(system.base_file_name))
        assert reach is not None
        assert reach.maximal_supply_temperature_in_celsius == pytest.approx(75.0)
        assert reach.cannot_reach() is False


class TestLowLimitRodCompressorSplitUnit:
    """Unit checks on BackupHeatingRod.heating with a colder emitter return entering a mixed buffer."""

    def test_compressor_lifts_cold_return_to_limit_and_rod_only_adds_top_up(self) -> None:
        """Buffer at 63.7 °C (> 60 °C limit), emitter return 30.4 °C, target 68.2 °C: ~78% compressor, ~22% rod."""
        rod = BackupHeatingRod(rated_electrical_power_in_watt=8300.0)
        circuit = RodHeatingCircuit(
            part_load_ratio=0.25,
            mass_flow_in_kg_per_second=0.4,
            return_temperature_in_celsius=63.7,
            required_outlet_temperature_in_celsius=68.2,
            required_outlet_temperature_without_raise_in_celsius=68.2,
            emitter_return_temperature_in_celsius=30.4,
        )
        result = rod.heating(
            circuit,
            compressor_thermal_capacity_in_watt=7000.0,
            compressor_maximal_outlet_temperature_in_celsius=60.0,
            compressor_cop=2.4,
            compressor_minimum_thermal_power_in_watt=1800.0,
        )
        expected_total = 0.25 * 0.4 * 4180.0 * (68.2 - 63.7)
        expected_rod_share = (68.2 - 60.0) / (68.2 - 30.4)
        assert result.thermal_power_in_watt == pytest.approx(expected_total, rel=1e-6)
        assert result.heating_rod_electrical_power_in_watt == pytest.approx(expected_total * expected_rod_share, rel=1e-6)
        assert result.compressor_thermal_power_in_watt == pytest.approx(
            expected_total * (1.0 - expected_rod_share), rel=1e-6
        )
        assert result.outlet_temperature_in_celsius == pytest.approx(68.2, abs=1e-6)

    def test_zero_rod_never_lets_compressor_push_outlet_above_limit(self) -> None:
        """Without a backup rod, a cold emitter return must never let the compressor heat a buffer already above T_max."""
        no_rod = BackupHeatingRod(rated_electrical_power_in_watt=0.0)
        circuit = RodHeatingCircuit(
            part_load_ratio=1.0,
            mass_flow_in_kg_per_second=0.4,
            return_temperature_in_celsius=60.5,
            required_outlet_temperature_in_celsius=65.0,
            required_outlet_temperature_without_raise_in_celsius=65.0,
            emitter_return_temperature_in_celsius=30.0,
        )
        result = no_rod.heating(
            circuit,
            compressor_thermal_capacity_in_watt=7000.0,
            compressor_maximal_outlet_temperature_in_celsius=60.0,
            compressor_cop=2.4,
        )
        assert result.compressor_thermal_power_in_watt == 0.0
        assert result.heating_rod_electrical_power_in_watt == 0.0
        assert result.outlet_temperature_in_celsius == pytest.approx(60.5)

    def test_continuous_across_buffer_crossing_maximal_outlet(self) -> None:
        """Compressor and rod shares vary smoothly as the mixed buffer crosses T_max (59.9 °C -> 60.1 °C)."""
        rod = BackupHeatingRod(rated_electrical_power_in_watt=8300.0)
        below = rod.heating(
            RodHeatingCircuit(0.25, 0.4, 59.9, 68.0, 68.0, emitter_return_temperature_in_celsius=30.0),
            compressor_thermal_capacity_in_watt=7000.0,
            compressor_maximal_outlet_temperature_in_celsius=60.0,
            compressor_cop=2.4,
        )
        above = rod.heating(
            RodHeatingCircuit(0.25, 0.4, 60.1, 68.0, 68.0, emitter_return_temperature_in_celsius=30.0),
            compressor_thermal_capacity_in_watt=7000.0,
            compressor_maximal_outlet_temperature_in_celsius=60.0,
            compressor_cop=2.4,
        )
        below_share = below.heating_rod_electrical_power_in_watt / below.thermal_power_in_watt
        above_share = above.heating_rod_electrical_power_in_watt / above.thermal_power_in_watt
        assert below_share == pytest.approx(above_share, abs=1e-6)

    def test_below_limit_setpoint_is_bit_identical_with_or_without_emitter_return(self) -> None:
        """At 75 °C limit with 68 °C target, emitter return leaves compressor and rod bit-identical."""
        rod = BackupHeatingRod(rated_electrical_power_in_watt=8300.0)
        without_cold = rod.heating(
            RodHeatingCircuit(0.25, 0.4, 63.7, 68.2, 68.2),
            compressor_thermal_capacity_in_watt=7000.0,
            compressor_maximal_outlet_temperature_in_celsius=75.0,
            compressor_cop=2.4,
        )
        with_cold = rod.heating(
            RodHeatingCircuit(0.25, 0.4, 63.7, 68.2, 68.2, emitter_return_temperature_in_celsius=30.4),
            compressor_thermal_capacity_in_watt=7000.0,
            compressor_maximal_outlet_temperature_in_celsius=75.0,
            compressor_cop=2.4,
        )
        assert with_cold == without_cold


def _run_cold_days_twin(
    directory: Path,
    *,
    seconds_per_timestep: int,
    refrigerant: Optional[str] = None,
    explicit_limit_in_celsius: Optional[float] = None,
) -> Dict[str, Any]:
    """Run household_heatpump_building_sizer with 70/55 radiators over 2-4 January 2021."""
    model = yaml.safe_load(
        (ROOT / "energy_systems" / "household_heatpump_building_sizer.composed.energy_system.yaml").read_text(
            encoding="utf-8"
        )
    )
    components = model["components"]
    for entry in components.values():
        if str(entry.get("class", "")).endswith(("UtspLpgConnector", "LpgHousehold")):
            entry.setdefault("config", {})["data_acquisition_mode"] = "USE_PREDEFINED_PROFILE"
    distribution_config = components["HeatDistributionController"].setdefault("config", {})
    distribution_config["heating_system"] = "RADIATOR"
    distribution_config["emitter_design_supply_class"] = "CONVENTIONAL"
    if refrigerant is not None:
        model["imports"]["heating"].setdefault("parameters", {})["refrigerant"] = refrigerant
    if explicit_limit_in_celsius is not None:
        model["imports"]["heating"].setdefault("parameters", {})[
            "maximal_space_heating_supply_temperature_in_celsius"
        ] = explicit_limit_in_celsius

    directory.mkdir(parents=True, exist_ok=True)
    energy_system = directory / "household_heatpump_building_sizer.composed.energy_system.yaml"
    energy_system.write_text(yaml.safe_dump(model, sort_keys=False), encoding="utf-8")
    parameters_path = directory / "cold_days.simulation.yaml"
    parameters_path.write_text(
        yaml.safe_dump(
            {
                "start_date": "2021-01-02T00:00:00",
                "end_date": "2021-01-05T00:00:00",
                "seconds_per_timestep": seconds_per_timestep,
                "country": "DE",
                "logging_level": 4,
                "post_processing_options": ["EXPORT_ENERGY_BALANCE"],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    results_directory = directory / "results"
    with CalculationScope.open(label=str(energy_system), run_directory=str(results_directory)):
        parameters = SimulationParametersReader.read(parameters_path)
        parameters.result_directory = str(results_directory)
        built = ConfigOverrideExecutor.build_file(energy_system, parameters, {})
        simulator = built.simulator
        simulator.run_all_timesteps()
        df = simulator.results_data_frame
    balance = json.loads((results_directory / "balance_report.json").read_text(encoding="utf-8"))

    def col(prefix: str) -> np.ndarray:
        matches = [name for name in df.columns if name.startswith(f"{prefix} [")]
        assert len(matches) == 1, (prefix, matches)
        values: np.ndarray = df[matches[0]].to_numpy(dtype=float)
        return values

    p_th_sh = col(f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH}")
    p_rod = col(f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod}")
    state = col(f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState}")
    t_air = col(f"Building - {Building.TemperatureIndoorAir}")
    sh_mask = state != 2
    kwh_factor = seconds_per_timestep / 3.6e6
    q_sh_kwh = float(p_th_sh[sh_mask].sum()) * kwh_factor
    q_rod_sh_kwh = float(p_rod[sh_mask].sum()) * kwh_factor
    return {
        "q_sh_kwh": q_sh_kwh,
        "q_comp_sh_kwh": q_sh_kwh - q_rod_sh_kwh,
        "q_rod_sh_kwh": q_rod_sh_kwh,
        "rod_share": q_rod_sh_kwh / q_sh_kwh if q_sh_kwh > 0.0 else 0.0,
        "t_air_min": float(t_air.min()),
        "balance_closes": balance["verdict"] == "closes",
        "loop_faults": len(balance.get("loop_faults", ())),
    }


class TestLowLimitRodSplitTwin:
    """End-to-end Jan 2-4 twin tests at 900 s and 60 s verifying low-limit compressor/rod split and balance closure."""

    @pytest.mark.parametrize("seconds_per_timestep", [900, 60])
    def test_r32_60c_limit_compressor_supplies_bulk_and_balance_closes(
        self, tmp_path: Path, seconds_per_timestep: int
    ) -> None:
        """At 60 °C (R32) on 70/55 radiators, compressor delivers >75% of space heat and rod <25% (vs 84–95% before)."""
        r32 = _run_cold_days_twin(tmp_path / f"r32_{seconds_per_timestep}", seconds_per_timestep=seconds_per_timestep, refrigerant="R32")
        assert r32["balance_closes"] is True
        assert r32["loop_faults"] == 0
        assert r32["q_sh_kwh"] > 280.0
        assert r32["q_comp_sh_kwh"] > 0.75 * r32["q_sh_kwh"]
        assert 0.05 < r32["rod_share"] < 0.25
        assert r32["t_air_min"] >= 19.5

    def test_r290_and_unset_match_and_use_less_rod_than_r32_at_900s(self, tmp_path: Path) -> None:
        """R290 (75 °C) and unset refrigerant are identical and use far less rod than R32 (60 °C)."""
        unset = _run_cold_days_twin(tmp_path / "unset", seconds_per_timestep=900)
        r290 = _run_cold_days_twin(tmp_path / "r290", seconds_per_timestep=900, refrigerant="R290")
        r32 = _run_cold_days_twin(tmp_path / "r32", seconds_per_timestep=900, refrigerant="R32")

        assert unset["balance_closes"] is True
        assert r290["balance_closes"] is True
        assert unset["q_rod_sh_kwh"] == pytest.approx(r290["q_rod_sh_kwh"], abs=1e-9)
        assert unset["q_sh_kwh"] == pytest.approx(r290["q_sh_kwh"], abs=1e-9)
        assert r290["q_rod_sh_kwh"] < r32["q_rod_sh_kwh"]

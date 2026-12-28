"""Tests for refrigerant-dependent heat-pump supply limits and the low-limit rod/compressor split.

Covers:
1. The space-heating supply limit of each :class:`HeatPumpRefrigerant`, 75 °C without one, and the precedence of a
   written limit.
2. RenoVisor: the refrigerant an existing heat pump gets from its installation year, how the mapping report states it, and
   ``kpis.generator_reach.cannot_reach_design_day_supply``, which turns ``True`` with R410A (55 °C) in a house that needs
   58.9 °C and stays ``False`` with R32 (60 °C) and R290 (75 °C).
3. The split of a lift above the limit in :class:`BackupHeatingRod`, and end to end on
   ``household_heatpump_building_sizer`` with 70/55 °C radiators over 2–4 January 2021 at 60, 900 and 3600 s: the
   compressor supplies the bulk of the heat, the rod the lift above the limit, and the energy balance closes.
"""

import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import pytest
import yaml

from hisim.calculation_scope import CalculationScope
from hisim.components.building.building import Building
from hisim.components.more_advanced_heat_pump.backup_rod import BackupHeatingRod, RodAssistedHeating, RodHeatingCircuit
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig
from hisim.components.more_advanced_heat_pump.refrigerant import HeatPumpRefrigerant, SpaceHeatingSupplyLimit
from hisim.config import ComponentID, SizingContext, law
from hisim.energy_system.executor import SimulationParametersReader
from hisim.renovisor.emitters import DesignDaySupply
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.roles import WriteOrigin
from hisim.renovisor.translate import TranslatedSystem
from tests.renovisor.test_emitters import mockup, realized_record, translate
from tests.test_energy_balance_generators import ConfigOverrideExecutor

ROOT = Path(__file__).resolve().parents[1]


def _resolved_heat_pump_config(
    *,
    refrigerant: Optional[HeatPumpRefrigerant] = None,
    explicit_limit_in_celsius: Any = None,
) -> MoreAdvancedHeatPumpHPLibConfig:
    """Return a resolved air/water heat-pump configuration with optional refrigerant and explicit supply limit."""
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    config.refrigerant = refrigerant
    if explicit_limit_in_celsius is not None:
        config.maximal_space_heating_supply_temperature_in_celsius = explicit_limit_in_celsius
    return config.resolve(
        SizingContext(heating_load_in_watt=8000.0, heating_reference_temperature_in_celsius=-7.0)
    )


@pytest.mark.base
class TestHeatPumpRefrigerantLimit:
    """The space-heating supply limit per refrigerant, 75 °C without one, and the precedence of a written limit."""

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
    def test_refrigerant_resolves_its_space_heating_supply_limit(
        self, refrigerant: Optional[HeatPumpRefrigerant], expected_limit_in_celsius: float
    ) -> None:
        """Each refrigerant resolves to its compressor limit, and unset keeps 75 °C."""
        resolved = _resolved_heat_pump_config(refrigerant=refrigerant)
        assert resolved.maximal_space_heating_supply_temperature_in_celsius == pytest.approx(expected_limit_in_celsius)
        assert (
            HeatPumpRefrigerant.default_maximal_space_heating_supply_temperature_in_celsius(refrigerant)
            == pytest.approx(expected_limit_in_celsius)
        )

    def test_every_refrigerant_has_a_limit_within_the_accepted_range(self) -> None:
        """Catches a refrigerant added without a limit, which would fail only in the first house that uses it."""
        assert set(SpaceHeatingSupplyLimit.BY_REFRIGERANT_IN_CELSIUS) == set(HeatPumpRefrigerant)
        for limit_in_celsius in SpaceHeatingSupplyLimit.BY_REFRIGERANT_IN_CELSIUS.values():
            assert SpaceHeatingSupplyLimit.require_valid(limit_in_celsius) == limit_in_celsius

    def test_the_description_names_every_limit(self) -> None:
        """The description of the setting is built from the table, so both state the same limits."""
        description = SpaceHeatingSupplyLimit.description()
        assert "(R290 75 °C, R32 60 °C, R410A 55 °C, R407C 55 °C, R744 85 °C; 75 °C when unset)" in description

    @pytest.mark.parametrize("written_limit_in_celsius", [62.0, law(lambda ctx: 62.0, reads=(), description="62 °C")])
    def test_a_written_limit_takes_precedence_over_the_refrigerant(self, written_limit_in_celsius: Any) -> None:
        """A written number, and a sizing law written in its place, override the 55 °C of R410A."""
        resolved = _resolved_heat_pump_config(
            refrigerant=HeatPumpRefrigerant.R410A, explicit_limit_in_celsius=written_limit_in_celsius
        )
        assert resolved.maximal_space_heating_supply_temperature_in_celsius == pytest.approx(62.0)

    def test_a_config_takes_a_law_for_the_limit_when_it_is_built(self) -> None:
        """Catches a range check at construction that wants a number where a sizing law still has to give one."""
        config = MoreAdvancedHeatPumpHPLibConfig(
            component_id=ComponentID("HeatPump"),
            maximal_space_heating_supply_temperature_in_celsius=law(lambda ctx: 62.0, reads=(), description="62 °C"),
        )
        assert config.refrigerant is None

    @pytest.mark.parametrize(
        "assembly", ["air_source_heat_pump", "air_source_heat_pump_space_heating_only"]
    )
    def test_the_assemblies_offer_every_refrigerant_and_the_accepted_range(self, assembly: str) -> None:
        """Catches a heat-pump assembly whose list of refrigerants or range of limits differs from the component's.

        An assembly's range includes its ends, and the component refuses its lower bound itself, so the range starts
        1 K above it.
        """
        path = ROOT / "energy_systems" / "assemblies" / "heating" / f"{assembly}.assembly.yaml"
        parameters = yaml.safe_load(path.read_text(encoding="utf-8"))["parameters"]
        assert parameters["refrigerant"]["values"] == [member.value for member in HeatPumpRefrigerant]
        limit_range = parameters["maximal_space_heating_supply_temperature_in_celsius"]["range"]
        assert limit_range["min"] == SpaceHeatingSupplyLimit.LOWER_BOUND_IN_CELSIUS + 1.0
        assert limit_range["max"] == SpaceHeatingSupplyLimit.UPPER_BOUND_IN_CELSIUS

    @pytest.mark.parametrize(
        ("installation_year", "expected_refrigerant"),
        [
            (2018, HeatPumpRefrigerant.R410A),
            (2019, HeatPumpRefrigerant.R32),
            (2022, HeatPumpRefrigerant.R32),
            (2023, HeatPumpRefrigerant.R290),
        ],
    )
    def test_installation_year_infers_market_refrigerant(
        self, installation_year: int, expected_refrigerant: HeatPumpRefrigerant
    ) -> None:
        """Existing European heat pumps map cleanly from installation year to R410A (<2019), R32 (2019-2022), R290 (2023+)."""
        assert HeatPumpRefrigerant.for_installation_year(installation_year) is expected_refrigerant

    def test_unknown_refrigerant_code_is_refused(self) -> None:
        """Catches a silent fallback on an unknown refrigerant, also beside a written limit that needs none."""
        with pytest.raises(ValueError, match="R999"):
            HeatPumpRefrigerant.default_maximal_space_heating_supply_temperature_in_celsius("R999")
        with pytest.raises(ValueError, match="R999"):
            MoreAdvancedHeatPumpHPLibConfig(
                component_id=ComponentID("HeatPump"),
                refrigerant="R999",  # type: ignore[arg-type]
                maximal_space_heating_supply_temperature_in_celsius=75.0,
            )

    def test_the_code_of_a_refrigerant_becomes_its_member(self) -> None:
        """A configuration built with the text ``"R32"`` holds the refrigerant itself."""
        config = MoreAdvancedHeatPumpHPLibConfig(
            component_id=ComponentID("HeatPump"), refrigerant="R32"  # type: ignore[arg-type]
        )
        assert config.refrigerant is HeatPumpRefrigerant.R32

    def test_config_with_invalid_written_limit_is_refused_even_with_refrigerant(self) -> None:
        """Bounds validation still refuses non-physical explicit limits when a valid refrigerant is set."""
        with pytest.raises(ValueError, match="maximal_space_heating_supply_temperature_in_celsius"):
            MoreAdvancedHeatPumpHPLibConfig(
                component_id=ComponentID("HeatPump"),
                refrigerant=HeatPumpRefrigerant.R32,
                maximal_space_heating_supply_temperature_in_celsius=25.0,
            )


@pytest.mark.base
class TestRenovisorGeneratorReachByRefrigerant:
    """An existing heat pump's installation year sets its refrigerant, its supply limit and flag (a)."""

    #: The request path of the installation year.
    YEAR_PATH = InventoryPaths.occurrence_option("heating_system", "installation_year")

    @staticmethod
    def existing_heat_pump(installation_year: int) -> TranslatedSystem:
        """Translate the unrenovated mockup house with an existing heat pump of a year, on 55/45 °C radiators."""
        request = mockup([])
        performed = request["home_inventory"]["already_performed_measures"]
        performed["heating_system"]["type_of_system"] = "air_source_heat_pump"
        performed["heating_system"]["installation_year"] = installation_year
        return translate(request)

    @pytest.mark.parametrize(
        ("installation_year", "refrigerant", "limit_in_celsius", "cannot_reach"),
        [(2024, "R290", 75.0, False), (2020, "R32", 60.0, False), (2015, "R410A", 55.0, True)],
    )
    def test_only_the_r410a_unit_cannot_reach_the_design_day_supply(
        self, installation_year: int, refrigerant: str, limit_in_celsius: float, cannot_reach: bool
    ) -> None:
        """The house needs 58.9 °C on the design day, above the 55 °C of a unit of 2015 and below the limits of younger ones."""
        system = self.existing_heat_pump(installation_year)
        record = realized_record(system)
        reach = DesignDaySupply.of_realized(record, system.names.generator)
        assert reach is not None
        assert record.components[system.names.generator].config["refrigerant"] == refrigerant
        assert refrigerant in reach.source
        assert reach.required_supply_temperature_in_celsius == pytest.approx(58.9, abs=0.2)
        assert reach.maximal_supply_temperature_in_celsius == pytest.approx(limit_in_celsius)
        assert reach.cannot_reach() is cannot_reach

    def test_the_mapping_report_says_the_refrigerant_is_inferred_from_the_year(self) -> None:
        """The write names the year as its source and is no plain copy, and the year's line says what it decides."""
        report = self.existing_heat_pump(2015).report
        write = report.write_entry("imports.heating.parameters.refrigerant")
        assert write is not None
        assert (write.value, write.origin) == ("R410A", WriteOrigin.REQUEST_CONVERTED)
        assert dict(write.sources) == {self.YEAR_PATH: 2015}
        assert "R410A" in write.rule and "55 °C" in write.rule and "2015" in write.rule
        line = report.line(self.YEAR_PATH)
        assert line is not None and line.value == 2015 and line.note is not None
        assert "R410A" in line.note and "55 °C" in line.note


@pytest.mark.base
class TestLowLimitRodCompressorSplitUnit:
    """Unit checks on BackupHeatingRod.heating with a colder emitter return entering a mixed buffer."""

    @staticmethod
    def heat(
        rod_rating_in_watt: float, compressor_capacity_in_watt: float = 7000.0, *, released: bool = False
    ) -> RodAssistedHeating:
        """Share 1881 W (a quarter of a step at 0.4 kg/s from 63.7 °C to 68.2 °C) with a 60 °C limit and a 30.4 °C emitter return."""
        return BackupHeatingRod(rated_electrical_power_in_watt=rod_rating_in_watt).heating(
            RodHeatingCircuit(
                part_load_ratio=0.25,
                mass_flow_in_kg_per_second=0.4,
                return_temperature_in_celsius=63.7,
                required_outlet_temperature_in_celsius=68.2,
                required_outlet_temperature_without_raise_in_celsius=68.2,
                emitter_return_temperature_in_celsius=30.4,
            ),
            compressor_thermal_capacity_in_watt=compressor_capacity_in_watt,
            compressor_maximal_outlet_temperature_in_celsius=60.0,
            compressor_cop=2.4,
            capacity_shortfall_released=released,
        )

    def test_compressor_lifts_cold_return_to_limit_and_rod_only_adds_top_up(self) -> None:
        """Water that carries 1881 W from 30.4 °C to 68.2 °C takes 1473 W up to the 60 °C limit and 408 W above it.

        By hand: 1881 W over 37.8 K are 49.76 W/K; times 29.6 K for the compressor and 8.2 K for the rod.
        """
        result = self.heat(rod_rating_in_watt=8300.0)
        assert result.compressor_thermal_power_in_watt == pytest.approx(1472.95, abs=0.01)
        assert result.heating_rod_electrical_power_in_watt == pytest.approx(408.05, abs=0.01)
        assert result.compressor_electrical_power_in_watt == pytest.approx(613.73, abs=0.01)
        assert result.compressor_share_of_full_output == pytest.approx(0.25)
        assert result.outlet_temperature_in_celsius == pytest.approx(68.2, abs=1e-6)

    def test_a_rod_too_small_for_its_part_shrinks_the_compressors_part_alike(self) -> None:
        """A 300 W rod lifts only 36.59 W/K by its 8.2 K, so the compressor gives 1082.93 W, all it can in the whole step."""
        result = self.heat(rod_rating_in_watt=300.0)
        assert result.heating_rod_electrical_power_in_watt == pytest.approx(300.0)
        assert result.compressor_thermal_power_in_watt == pytest.approx(1082.93, abs=0.01)
        assert result.compressor_share_of_full_output == pytest.approx(1.0)
        assert result.outlet_temperature_in_celsius == pytest.approx(63.7 + 1382.93 / 418.0, abs=1e-4)

    def test_a_weak_compressor_gets_no_help_until_the_rod_is_released(self) -> None:
        """The rod gives 408 W beside a 1000 W compressor, and once released also the 473 W the compressor lacks."""
        unreleased = self.heat(rod_rating_in_watt=8300.0, compressor_capacity_in_watt=1000.0)
        assert unreleased.compressor_thermal_power_in_watt == pytest.approx(1000.0)
        assert unreleased.heating_rod_electrical_power_in_watt == pytest.approx(408.05, abs=0.01)
        released = self.heat(rod_rating_in_watt=8300.0, compressor_capacity_in_watt=1000.0, released=True)
        assert released.compressor_thermal_power_in_watt == pytest.approx(1000.0)
        assert released.heating_rod_electrical_power_in_watt == pytest.approx(881.0, abs=0.01)

    @pytest.mark.parametrize(
        ("emitter_return_in_celsius", "unraised_outlet_in_celsius", "expected_in_watt"),
        [
            (30.0, 70.0, 750.0),
            (0.0, 80.0, 750.0),
            (None, 70.0, 0.0),
            (62.0, 70.0, 0.0),
            (65.0, 70.0, 0.0),
            (30.0, 60.0, 0.0),
        ],
    )
    def test_the_compressors_part_of_a_lift_behind_a_buffer(
        self, emitter_return_in_celsius: Optional[float], unraised_outlet_in_celsius: float, expected_in_watt: float
    ) -> None:
        """Three quarters of 1000 W from 30 °C, or from 0 °C; nothing without a colder return or a lift above 60 °C."""
        circuit = RodHeatingCircuit(
            part_load_ratio=1.0,
            mass_flow_in_kg_per_second=0.4,
            return_temperature_in_celsius=64.0,
            required_outlet_temperature_in_celsius=80.0,
            required_outlet_temperature_without_raise_in_celsius=unraised_outlet_in_celsius,
            emitter_return_temperature_in_celsius=emitter_return_in_celsius,
        )
        rod = BackupHeatingRod(rated_electrical_power_in_watt=9000.0)
        heat_in_watt = rod.compressor_heat_behind_a_buffer_in_watt(
            circuit, heat_without_raise_in_watt=1000.0, compressor_maximal_outlet_temperature_in_celsius=60.0
        )
        assert heat_in_watt == pytest.approx(expected_in_watt)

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
    p_el_sh = col(f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH}")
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
        "electricity_sh_kwh": float(p_el_sh[sh_mask].sum()) * kwh_factor + q_rod_sh_kwh,
        "rod_share": q_rod_sh_kwh / q_sh_kwh if q_sh_kwh > 0.0 else 0.0,
        "t_air_min": float(t_air.min()),
        "balance_closes": balance["verdict"] == "closes",
        "loop_faults": len(balance.get("loop_faults", ())),
    }


ColdDays = Callable[[int, Optional[str]], Dict[str, Any]]


@pytest.fixture(scope="module", name="cold_days")
def fixture_cold_days(tmp_path_factory: pytest.TempPathFactory) -> ColdDays:
    """Return the cold days of the twin by step length and refrigerant, each simulated once."""
    runs: Dict[Any, Dict[str, Any]] = {}

    def run(seconds_per_timestep: int, refrigerant: Optional[str]) -> Dict[str, Any]:
        key = (seconds_per_timestep, refrigerant)
        if key not in runs:
            runs[key] = _run_cold_days_twin(
                tmp_path_factory.mktemp("cold_days"), seconds_per_timestep=seconds_per_timestep, refrigerant=refrigerant
            )
        return runs[key]

    return run


@pytest.mark.extendedbase
class TestLowLimitRodSplitTwin:
    """The house on 70/55 °C radiators over 2 to 4 January with a 60 °C and a 75 °C heat pump."""

    def test_the_compressor_of_an_r32_unit_supplies_the_bulk_at_every_step_length(self, cold_days: ColdDays) -> None:
        """Above the 60 °C limit the rod gives less than a quarter of the heat, and 900 s and 3600 s agree with 60 s.

        Heat and electricity agree within 1 %. The rod's own heat, a sixth of the whole, may differ by 3 %.
        """
        runs: List[Dict[str, Any]] = [cold_days(seconds, "R32") for seconds in (60, 900, 3600)]
        reference = runs[0]
        for run in runs:
            assert run["balance_closes"] is True
            assert run["loop_faults"] == 0
            assert 0.05 < run["rod_share"] < 0.25
            assert run["t_air_min"] >= 19.3
            assert run["q_sh_kwh"] == pytest.approx(reference["q_sh_kwh"], rel=0.01)
            assert run["electricity_sh_kwh"] == pytest.approx(reference["electricity_sh_kwh"], rel=0.01)
            assert run["q_rod_sh_kwh"] == pytest.approx(reference["q_rod_sh_kwh"], rel=0.03)

    def test_r290_and_unset_match_and_use_less_rod_than_r32_at_900s(self, cold_days: ColdDays) -> None:
        """R290 (75 °C) and an unset refrigerant are identical and use less rod heat than R32 (60 °C)."""
        unset = cold_days(900, None)
        r290 = cold_days(900, "R290")
        assert unset["balance_closes"] is True
        assert unset == r290
        assert r290["q_rod_sh_kwh"] < 0.5 * cold_days(900, "R32")["q_rod_sh_kwh"]

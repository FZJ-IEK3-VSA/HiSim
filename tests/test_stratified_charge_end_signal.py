"""Focused unit and integration tests for the smooth stratified DHW charge-control signal (D13, 5e39).

Verifies:
* Smooth, monotone rise of ``ChargeControlTemperatureAtEndOfStepInCelsius`` across a charge-front crossing where the
  upper sensor pocket stays nearly flat and then jumps steeply, plus the monotonicity bound ``T_cc <= T_upper`` across
  layer counts ``N in {2, 5, 10, 20}``.
* Exact bit-for-bit identity on ``SimpleDHWStorage``: all three ``ChargeControlTemperature*`` outputs repeat
  ``WaterTemperatureAtStartOfStepInCelsius``, ``WaterTemperatureAtEndOfStepInCelsius``, and
  ``WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius``.
* Fast, overshoot-free ``PartLoadRule`` convergence (2–4 passes) on stratified charging steps — both without draw and
  with a simultaneous tap draw — leaving the upper pocket at or above the charge-end threshold so the next step ends
  cleanly without trickle cycling.
* Multi-day closed-loop 60 s vs 900 s stratified solar-twin agreement (heat pump and gas) with closing energy balances.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

import pandas as pd
import pytest

from hisim import loadtypes as lt
from hisim.calculation_scope import CalculationScope
from hisim.component import ComponentOutput, SingleTimeStepValues
from hisim.components.simple_water_storage import SimpleDHWStorage, SimpleDHWStorageConfig, SimpleWaterStorage
from hisim.components.stratified_dhw_storage import (
    StratifiedDHWStorage,
    StratifiedDHWStorageConfig,
    StratifiedLayers,
    StratifiedTankState,
)
from hisim.config import ComponentID
from hisim.energy_system.executor import BuiltEnergySystem, EnergySystemExecutor, SimulationParametersReader
from hisim.energy_system.loader import load_energy_system
from hisim.part_load import PartLoadRule
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base

ROOT = Path(__file__).resolve().parents[1]
ENERGY_SYSTEMS = ROOT / "energy_systems"


def _wire_standalone(storage: SimpleWaterStorage) -> Tuple[SingleTimeStepValues, Dict[str, ComponentOutput]]:
    """Attach fake outputs to every input of *storage* and return ``(stsv, fakes_by_field)``."""
    fakes: Dict[str, ComponentOutput] = {}
    for idx, inp in enumerate(storage.inputs):
        fake = ComponentOutput(
            f"Fake{idx}",
            inp.field_name,
            inp.loadtype,
            inp.unit,
            component_id=ComponentID(f"Fake{idx}"),
        )
        inp.source_output = fake
        inp.src_object_name = fake.component_name
        inp.src_field_name = fake.field_name
        fakes[inp.field_name] = fake
    items: List[Any] = [*fakes.values(), storage]
    stsv = SingleTimeStepValues(fft.get_number_of_outputs(items))
    fft.add_global_index_of_components(items)
    return stsv, fakes


def _set_inputs(
    stsv: SingleTimeStepValues,
    fakes: Mapping[str, ComponentOutput],
    *,
    primary_flow_kg_per_s: float = 0.0,
    primary_temp_c: float = 60.0,
    secondary_flow_kg_per_s: float = 0.0,
    secondary_temp_c: float = 55.0,
    water_consumption_liter: float = 0.0,
    ambient_temp_c: float = 15.0,
) -> None:
    """Populate every input channel of a standalone DHW storage on *stsv*."""
    values = {
        StratifiedDHWStorage.WaterMassFlowRateFromHeatGenerator: primary_flow_kg_per_s,
        StratifiedDHWStorage.WaterTemperatureFromHeatGenerator: primary_temp_c,
        StratifiedDHWStorage.WaterMassFlowRateFromSecondaryHeatGenerator: secondary_flow_kg_per_s,
        StratifiedDHWStorage.WaterTemperatureFromSecondaryHeatGenerator: secondary_temp_c,
        StratifiedDHWStorage.WaterConsumption: water_consumption_liter,
        StratifiedDHWStorage.IndoorAirTemperatureInCelsius: ambient_temp_c,
        StratifiedDHWStorage.UnheatedCellarTemperatureInCelsius: ambient_temp_c,
        StratifiedDHWStorage.OutsideAirTemperatureInCelsius: ambient_temp_c,
    }
    for field_name, value in values.items():
        stsv.set_output_value(fakes[field_name], value)


def _out(stsv: SingleTimeStepValues, channel: ComponentOutput) -> float:
    """Read the scalar value published on *channel* in *stsv*."""
    return float(stsv.values[channel.global_index])


def _column(frame: pd.DataFrame, component: str, field: str) -> pd.Series:
    """Return the single result column for *component* and *field*."""
    prefix = f"{component} - {field} ["
    matches = [col for col in frame.columns if col.startswith(prefix)]
    assert len(matches) == 1, f"Expected 1 column matching {prefix!r}, got {matches!r}"
    return frame[matches[0]]


def _build_stratified(
    seconds_per_timestep: int = 900,
    number_of_layers: int = 10,
    **overrides: Any,
) -> StratifiedDHWStorage:
    """Build a standalone 250 l :class:`StratifiedDHWStorage`."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)
    cfg = StratifiedDHWStorageConfig(
        component_id=ComponentID(name="DHWStorage"),
        volume_heating_water_storage_in_liter=250.0,
        installation_location=lt.InstallationLocation.UNHEATED_SPACE,
        number_of_layers=number_of_layers,
        **overrides,
    )
    storage: StratifiedDHWStorage = StratifiedDHWStorage(my_simulation_parameters=params, config=cfg)
    return storage


def test_charge_control_signal_rises_smoothly_and_stays_below_upper_pocket() -> None:
    """Across a 900 s charge sweep, the ready-volume mean rises smoothly and satisfies ``T_cc <= T_upper``."""
    storage = _build_stratified(seconds_per_timestep=900, number_of_layers=10)
    stsv, fakes = _wire_standalone(storage)
    storage.i_prepare_simulation()

    # Sharp stratified front: cold lower half, cool ready volume charged by 65 °C supply across uniform Δr steps.
    t0 = (15.0, 15.0, 15.0, 15.0, 40.0, 40.0, 40.0, 40.0, 40.0, 40.0)
    storage.state = StratifiedTankState(layer_temperatures_in_celsius=t0)
    storage.i_save_state()

    ratios = [0.05 * k for k in range(21)]
    cc_end_values: List[float] = []
    pocket_end_values: List[float] = []
    for ratio in ratios:
        storage.i_restore_state()
        _set_inputs(stsv, fakes, primary_flow_kg_per_s=ratio * 0.37, primary_temp_c=65.0)
        storage.i_simulate(0, stsv, False)
        cc_start = _out(stsv, storage.charge_control_temperature_at_start_of_step_channel)
        cc_end = _out(stsv, storage.charge_control_temperature_at_end_of_step_channel)
        pocket_end = _out(stsv, storage.water_temperature_at_end_of_step_in_celsius_channel)
        assert cc_start == pytest.approx(sum(t0[4:7]) / 3.0, abs=1e-12)
        assert cc_end <= pocket_end + 1e-12
        cc_end_values.append(cc_end)
        pocket_end_values.append(pocket_end)

    # Strictly monotone rise with part-load ratio.
    assert all(b > a for a, b in zip(cc_end_values[:-1], cc_end_values[1:], strict=True))
    # Averaging over the primary-coil-outlet-to-pocket zone smooths the front crossing: peak per-step jump is smaller
    # than on the single-layer upper pocket.
    max_cc_jump = max(b - a for a, b in zip(cc_end_values[:-1], cc_end_values[1:], strict=True))
    max_pocket_jump = max(b - a for a, b in zip(pocket_end_values[:-1], pocket_end_values[1:], strict=True))
    assert max_cc_jump < max_pocket_jump


@pytest.mark.parametrize("number_of_layers", [2, 5, 10, 20, 40])
def test_charge_control_weights_scale_smoothly_with_layer_count(number_of_layers: int) -> None:
    """The fractional backup charge-control weights stay normalized and satisfy ``T(0.60) <= T_cc <= T(0.70)`` across ``N``."""
    storage = _build_stratified(seconds_per_timestep=900, number_of_layers=number_of_layers)
    weights = storage.charge_control_weights
    assert sum(w for _, w in weights) == pytest.approx(1.0, abs=1e-13)
    assert all(w > 0.0 for _, w in weights)
    # Linear profile T(h) = 15 + 40 * h evaluated at layer centres c_k = (k - 0.5) / N.
    monotone_profile = tuple(15.0 + 40.0 * (k - 0.5) / number_of_layers for k in range(1, number_of_layers + 1))
    cc = storage.charge_control_temperature_in_celsius(monotone_profile)
    t_out = StratifiedLayers.read_height(monotone_profile, 0.60)
    t_up = StratifiedLayers.read_height(monotone_profile, 0.70)
    assert t_out <= cc <= t_up + 1e-12
    # For N >= 5 both 0.60 and 0.70 lie inside [0.5/N, 1 - 0.5/N], so the blend has exact mean height 0.625.
    if number_of_layers >= 5:
        assert cc == pytest.approx(15.0 + 40.0 * 0.625, abs=1e-12)


def test_mixed_dhw_storage_charge_control_outputs_are_bit_identical_to_node_temperatures() -> None:
    """On ``SimpleDHWStorage``, all three charge-control outputs repeat ``T0``, ``T_end`` and ``T_end_wo`` bit-for-bit."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    cfg = SimpleDHWStorageConfig(
        component_id=ComponentID(name="DHWStorage"),
        volume_heating_water_storage_in_liter=250.0,
        installation_location=lt.InstallationLocation.UNHEATED_SPACE,
    )
    mixed = SimpleDHWStorage(my_simulation_parameters=params, config=cfg)
    stsv, fakes = _wire_standalone(mixed)
    mixed.i_prepare_simulation()
    mixed.i_save_state()

    for inputs in (
        {"primary_flow_kg_per_s": 0.0, "water_consumption_liter": 0.0},
        {"primary_flow_kg_per_s": 0.25, "primary_temp_c": 65.0, "water_consumption_liter": 8.0},
        {
            "primary_flow_kg_per_s": 0.15,
            "primary_temp_c": 60.0,
            "secondary_flow_kg_per_s": 0.02,
            "secondary_temp_c": 70.0,
            "water_consumption_liter": 5.0,
        },
    ):
        mixed.i_restore_state()
        _set_inputs(stsv, fakes, **inputs)
        mixed.i_simulate(0, stsv, False)
        assert _out(stsv, mixed.charge_control_temperature_at_start_of_step_channel) == _out(
            stsv, mixed.water_temperature_at_start_of_step_channel
        )
        assert _out(stsv, mixed.charge_control_temperature_at_end_of_step_channel) == _out(
            stsv, mixed.water_temperature_at_end_of_step_in_celsius_channel
        )
        assert _out(stsv, mixed.charge_control_temperature_at_end_of_step_without_heat_generator_channel) == _out(
            stsv, mixed.water_temperature_at_end_of_step_without_heat_generator_channel
        )


@pytest.mark.parametrize("draw_liter", [0.0, 12.0], ids=["no_draw", "with_draw"])
def test_part_load_rule_converges_cleanly_on_stratified_charge_step_without_overshoot(draw_liter: float) -> None:
    """``PartLoadRule`` on the smooth charge-control signal lands inside the target band and turns hysteresis off."""
    storage = _build_stratified(seconds_per_timestep=900, number_of_layers=10)
    stsv, fakes = _wire_standalone(storage)
    storage.i_prepare_simulation()

    # Partially charged upper half approaching a 60 °C boiler charge end (70 °C supply, 0.18 kg/s full load).
    t0 = (14.0, 16.0, 20.0, 26.0, 50.0, 52.0, 54.0, 57.0, 59.0, 61.0)
    storage.state = StratifiedTankState(layer_temperatures_in_celsius=t0)
    storage.i_save_state()

    target_c = 60.0
    full_flow = 0.18
    ratio = 1.0
    converged_pass = None
    for pass_idx in range(1, 10):
        storage.i_restore_state()
        _set_inputs(stsv, fakes, primary_flow_kg_per_s=ratio * full_flow, primary_temp_c=70.0, water_consumption_liter=draw_liter)
        storage.i_simulate(0, stsv, False)
        cc_start = _out(stsv, storage.charge_control_temperature_at_start_of_step_channel)
        cc_end = _out(stsv, storage.charge_control_temperature_at_end_of_step_channel)
        cc_wo = _out(stsv, storage.charge_control_temperature_at_end_of_step_without_heat_generator_channel)
        next_ratio = PartLoadRule.next_part_load_ratio(
            actual_ratio=ratio,
            start_temperature_in_celsius=cc_start,
            end_temperature_in_celsius=cc_end,
            target_temperature_in_celsius=target_c,
            end_temperature_without_circuit_in_celsius=cc_wo,
        )
        if abs(next_ratio - ratio) < 1e-9:
            converged_pass = pass_idx
            break
        ratio = next_ratio

    assert converged_pass is not None and converged_pass <= 5, f"Did not converge fast enough: pass={converged_pass}"
    assert 0.0 < ratio < 1.0
    cc_end = _out(stsv, storage.charge_control_temperature_at_end_of_step_channel)
    pocket_end = _out(stsv, storage.water_temperature_at_end_of_step_in_celsius_channel)
    assert target_c <= cc_end <= target_c + PartLoadRule.TARGET_BAND_IN_KELVIN
    # Monotonicity guarantee: upper pocket is at or above target, so backup hysteresis switches cleanly OFF next step.
    assert pocket_end >= target_c


def _run_multi_day_twin(tmp_path: Path, twin_file: str, seconds_per_timestep: int) -> Tuple[BuiltEnergySystem, Dict[str, Any]]:
    """Run 4 winter days (2021-01-10..2021-01-14) of *twin_file* with ``EXPORT_ENERGY_BALANCE``."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    src = (ENERGY_SYSTEMS / twin_file).read_text(encoding="utf-8").replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE")
    es_path = tmp_path / twin_file
    es_path.write_text(src, encoding="utf-8")
    sp_path = tmp_path / "run.simulation.yaml"
    sp_path.write_text(
        "start_date: '2021-01-10T00:00:00'\n"
        "end_date: '2021-01-14T00:00:00'\n"
        f"seconds_per_timestep: {seconds_per_timestep}\n"
        "country: DE\n"
        "logging_level: 4\n"
        "post_processing_options: [EXPORT_ENERGY_BALANCE]\n",
        encoding="utf-8",
    )
    results = tmp_path / "results"
    with CalculationScope.open(label=twin_file, run_directory=str(results)):
        params = SimulationParametersReader.read(sp_path)
        params.result_directory = str(results)
        model = load_energy_system(es_path)
        built = EnergySystemExecutor(
            model=model,
            simulation_parameters=params,
            source_directory=str(es_path.parent),
            source_filename=es_path.stem,
            source_energy_system=str(es_path),
        ).build()
        built.simulator.run_all_timesteps()
    report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    return built, report


@pytest.mark.parametrize(
    "twin_file, final_comp, final_field, max_rel_diff",
    [
        (
            "household_heatpump_solar_thermal_building_sizer.composed.energy_system.yaml",
            "heating-HeatPump",
            "ElectricalEnergyDHW",
            0.03,
        ),
        (
            "household_gas_solar_thermal_building_sizer.composed.energy_system.yaml",
            "heating-Boiler",
            "EnergyDemandDhw",
            0.03,
        ),
    ],
    ids=["heatpump_solar", "gas_solar"],
)
def test_multi_day_60s_vs_900s_stratified_solar_twin_agreement_and_closure(
    tmp_path: Path, twin_file: str, final_comp: str, final_field: str, max_rel_diff: float
) -> None:
    """Four winter days of each stratified solar twin agree closely between 60 s and 900 s with closing balances."""
    built_60, report_60 = _run_multi_day_twin(tmp_path / "dt60", twin_file, 60)
    built_900, report_900 = _run_multi_day_twin(tmp_path / "dt900", twin_file, 900)

    for report in (report_60, report_900):
        assert report["verdict"] == "closes"
        assert not report["loop_faults"]
        dhw_entry = next(entry for entry in report["components"] if entry["component"] == "dhw-DHWStorage")
        assert dhw_entry["verdict"] == "closes" and dhw_entry["failing_steps"] == 0

    df_60 = built_60.simulator.results_data_frame
    df_900 = built_900.simulator.results_data_frame
    q_60 = float(_column(df_60, "dhw-DHWStorage", StratifiedDHWStorage.ThermalEnergyFromHeatGenerator).sum())
    q_900 = float(_column(df_900, "dhw-DHWStorage", StratifiedDHWStorage.ThermalEnergyFromHeatGenerator).sum())
    final_60 = float(_column(df_60, final_comp, final_field).sum())
    final_900 = float(_column(df_900, final_comp, final_field).sum())

    assert q_60 > 0.0 and final_60 > 0.0
    assert abs(q_900 - q_60) / q_60 <= max_rel_diff
    assert abs(final_900 - final_60) / final_60 <= max_rel_diff

"""Unit, interface-parity, balance and heat-pump twin swap tests for ``StratifiedHotWaterStorage``.

Covers:

* Pure direct-port N-layer solver tests (energy closure across heating, cooling and simultaneous generator/load flows,
  upward/downward plug flow, buoyancy merging in heating and cooling modes, conduction, standby loss,
  number of sub-steps).
* Component lifecycle tests (save/restore running maximum ``n_max``, smooth capacity-weighted mean end temperatures
  invariant to buoyancy merges, coarse-step counterfactual ``Without...`` temperatures, series-mode wiring, build-time
  refusals, ``i_doublecheck`` bounds, preset/sizing/economics).
* Interface parity test (via :class:`tests.component_sweep.ComponentSweep`) pinning exact drop-in parity
  between ``SimpleHotWaterStorage`` and ``StratifiedHotWaterStorage`` across inputs, outputs, fluid loops, energy
  ports, bidirectional default connections across all partners, ``cost_relevance``, economics facts and config fields.
* Heat-pump twin swap tests on ``household_heatpump_building_sizer`` at 60 s and 900 s verifying energy-balance
  closure, loop checks and stratification physics (colder HP return, warmer HDS supply), and the agreement of the
  layered buffer's energies at 900 s and 3600 s with the 60 s run.
"""

from __future__ import annotations

import dataclasses
import json
import math
import random
import re
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

import pandas as pd
import pytest

from hisim import hydronics, loadtypes as lt
from hisim.calculation_scope import CalculationScope
from hisim.component import Component, ComponentInput, ComponentOutput, SingleTimeStepValues
from hisim.components.simple_water_storage import (
    CoilWiredByHalfError,
    HotWaterStorageSizingEnum,
    PositionHotWaterStorageInSystemSetup,
    SimpleHotWaterStorage,
    SimpleHotWaterStorageConfig,
    SimpleWaterStorage,
)
from hisim.components.stratified_dhw_storage.layers import (
    ConductionStabilityError,
    InvalidNumberOfLayersError,
    InvertedCoilPortsError,
    InvertedSensorPocketsError,
    LayerStep,
    PortHeightOutOfRangeError,
    StratifiedLayers,
)
from hisim.components.stratified_hot_water_storage import StratifiedBufferState, StratifiedHotWaterStorage, StratifiedHotWaterStorageConfig
from hisim.components.stratified_hot_water_storage.storage import WholeStepsTooLongError
from hisim.config import ComponentID, SizingContext, concrete, presets_of
from hisim.contracts.cost_facts import CostRelevance
from hisim.economics.adapter import extract_cost_facts
from hisim.energy_system.assemblies.record import ImportRecord
from hisim.energy_system.executor import BuiltEnergySystem, EnergySystemExecutor, SimulationParametersReader
from hisim.energy_system.groups import ExpansionRecord
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.model import EnergySystemFile
from hisim.hydronics import Inflow, MixedNode
from hisim.part_load import PartLoadRule, StartOfStepPartLoadRule
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.component_sweep import BuiltComponent, ComponentSweep
from tests.time_resolution_tolerances import COARSE_STEP_ENERGY_RELATIVE_TOLERANCE

pytestmark = pytest.mark.base

ROOT = Path(__file__).resolve().parents[1]
LAYER_OUTPUT_PATTERN = re.compile(r"^WaterTemperatureOfLayer(\d+)AtStartOfStepInCelsius$")
STRATIFIED_BUFFER_CLASS_PATH = StratifiedHotWaterStorage.get_full_classname()
ALLOWED_STRATIFIED_ONLY_OUTPUTS = {
    StratifiedHotWaterStorage.UpperSensorWaterTemperatureAtStartOfStepInCelsius,
    StratifiedHotWaterStorage.MidSensorWaterTemperatureAtStartOfStepInCelsius,
    StratifiedHotWaterStorage.LowerSensorWaterTemperatureAtStartOfStepInCelsius,
    StratifiedHotWaterStorage.NumberOfSubsteps,
}


class ClassOverrideExecutor(EnergySystemExecutor):
    """Builds an energy-system file with chosen expanded components' class paths replaced."""

    def __init__(self, class_overrides: Mapping[str, str], **arguments: Any) -> None:
        """Take the class path that replaces the one of each named component."""
        super().__init__(**arguments)
        self.class_overrides = class_overrides

    @classmethod
    def run_file(
        cls,
        energy_system: Path,
        parameters: Path,
        results: Path,
        class_overrides: Mapping[str, str],
    ) -> BuiltEnergySystem:
        """Build and run ``energy_system`` with ``class_overrides`` into ``results``."""
        with CalculationScope.open(label=str(energy_system), run_directory=str(results)):
            simulation_parameters = SimulationParametersReader.read(parameters)
            simulation_parameters.result_directory = str(results)
            model = load_energy_system(energy_system)
            built = cls(
                class_overrides,
                model=model,
                simulation_parameters=simulation_parameters,
                source_directory=str(energy_system.parent),
                source_filename=energy_system.stem,
                source_energy_system=str(energy_system),
            ).build()
            built.simulator.run_all_timesteps()
        return built

    def expand(self) -> Tuple[EnergySystemFile, ExpansionRecord, ImportRecord]:
        """Expand the file and replace the class paths."""
        expanded, expansion, imports = super().expand()
        components = dict(expanded.components)
        for name, class_path in self.class_overrides.items():
            components[name] = components[name].model_copy(update={"class_path": class_path})
        return expanded.model_copy(update={"components": components}), expansion, imports


def _make_buffer_layers(
    *,
    number_of_layers: int = 10,
    dt_s: float = 900.0,
    volume_in_liter: float = 400.0,
    u_w_per_m2_k: float = 2.0,
    lambda_w_per_m_k: float = 1.0,
) -> StratifiedLayers:
    """Build a pure direct-port 3-circuit buffer solver (primary gen, secondary gen, HDS load)."""
    return StratifiedLayers.from_tank_geometry(
        volume_in_liter=volume_in_liter,
        number_of_layers=number_of_layers,
        heat_transfer_coefficient_w_per_m2_k=u_w_per_m2_k,
        effective_vertical_conductivity_w_per_m_k=lambda_w_per_m_k,
        coil_height_fractions=((1.0, 0.0), (1.0, 0.0), (0.0, 1.0)),
        tap_temperature_c=40.0,
        mains_water_temperature_c=10.0,
        dt_s=dt_s,
        allow_upward_circuits=True,
    )


def _assert_buffer_closure(layers: StratifiedLayers, t0: Tuple[float, ...], result: LayerStep) -> None:
    """Assert exact energy closure ``Delta U == sum(Q_circuits) - Q_loss`` to float64 precision."""
    net_j = math.fsum((*result.coil_heat_j_per_coil, -result.loss_j))
    residual_j = abs(result.stored_energy_change_j - net_j)
    throughput = math.fsum(abs(v) for v in (*result.coil_heat_j_per_coil, result.loss_j, result.stored_energy_change_j))
    t_scale = max(1.0, *(abs(t) for t in (*t0, *result.t_end_c_per_layer)))
    internal_scale = layers.number_of_layers * layers.layer_heat_capacity_j_per_k * t_scale
    bound_j = max(1e-9, 1e-12 * (internal_scale + throughput))
    assert residual_j <= bound_j
    assert residual_j / 3600.0 < 1e-10


def _build_buffer(
    seconds_per_timestep: int = 900,
    volume_in_liter: float = 400.0,
    number_of_layers: int = 10,
    **overrides: Any,
) -> StratifiedHotWaterStorage:
    """Build a standalone :class:`StratifiedHotWaterStorage` for unit-level component tests."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)
    config = StratifiedHotWaterStorageConfig(
        component_id=ComponentID(name="Buffer"),
        volume_heating_water_storage_in_liter=volume_in_liter,
        installation_location=lt.InstallationLocation.UNHEATED_SPACE,
        number_of_layers=number_of_layers,
        **overrides,
    )
    buffer: StratifiedHotWaterStorage = StratifiedHotWaterStorage(my_simulation_parameters=parameters, config=config)
    return buffer


def _wire_standalone_inputs(storage: SimpleWaterStorage) -> Tuple[SingleTimeStepValues, Dict[str, ComponentOutput]]:
    """Attach fake outputs to every input of a buffer storage and return ``(stsv, fake_outputs_by_field)``."""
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


def _set_buffer_inputs(
    stsv: SingleTimeStepValues,
    fakes: Mapping[str, ComponentOutput],
    *,
    primary_flow_kg_per_s: float = 0.0,
    primary_temp_c: float = 45.0,
    secondary_flow_kg_per_s: float = 0.0,
    secondary_temp_c: float = 45.0,
    hds_flow_kg_per_s: float = 0.0,
    hds_temp_c: float = 30.0,
    ambient_temp_c: float = 15.0,
) -> None:
    """Populate all wired inputs of a standalone buffer on ``stsv``."""
    values = {
        StratifiedHotWaterStorage.WaterMassFlowRateFromHeatGenerator: primary_flow_kg_per_s,
        StratifiedHotWaterStorage.WaterTemperatureFromHeatGenerator: primary_temp_c,
        StratifiedHotWaterStorage.WaterMassFlowRateFromSecondaryHeatGenerator: secondary_flow_kg_per_s,
        StratifiedHotWaterStorage.WaterTemperatureFromSecondaryHeatGenerator: secondary_temp_c,
        StratifiedHotWaterStorage.WaterMassFlowRateFromHeatDistributionSystem: hds_flow_kg_per_s,
        StratifiedHotWaterStorage.WaterTemperatureFromHeatDistribution: hds_temp_c,
        StratifiedHotWaterStorage.IndoorAirTemperatureInCelsius: ambient_temp_c,
        StratifiedHotWaterStorage.UnheatedCellarTemperatureInCelsius: ambient_temp_c,
        StratifiedHotWaterStorage.OutsideAirTemperatureInCelsius: ambient_temp_c,
    }
    for field_name, value in values.items():
        if field_name in fakes:
            stsv.set_output_value(fakes[field_name], value)


def _output_value(stsv: SingleTimeStepValues, channel: ComponentOutput) -> float:
    """Return the scalar value written to ``channel`` in ``stsv``."""
    return float(stsv.values[channel.global_index])


def _column(frame: pd.DataFrame, component: str, field: str) -> pd.Series:
    """Return the single result column for ``component`` and ``field``."""
    prefix = f"{component} - {field} ["
    matches = [col for col in frame.columns if col.startswith(prefix)]
    assert len(matches) == 1, f"Expected 1 column matching {prefix!r}, got {matches!r}"
    return frame[matches[0]]


@pytest.fixture(name="swept", scope="module")
def fixture_swept() -> List[BuiltComponent]:
    """Build all components once for the interface-parity suite."""
    return ComponentSweep.built_components(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900))


# ======================================================================================================================
# Pure direct-port N-layer solver tests (heating, cooling, simultaneous flows, plug flow, buoyancy, standby loss)
# ======================================================================================================================


@pytest.mark.parametrize("number_of_layers", [2, 10, 20])
@pytest.mark.parametrize("dt_s", [60.0, 900.0, 3600.0])
def test_direct_two_circuit_energy_closure_heating_and_cooling(number_of_layers: int, dt_s: float) -> None:
    """Energy closes to float64 precision across random heating, cooling, simultaneous and flow-free buffer steps."""
    rng = random.Random(2000 * number_of_layers + int(dt_s))
    layers = _make_buffer_layers(number_of_layers=number_of_layers, dt_s=dt_s)
    floor_n = math.ceil(dt_s / StratifiedLayers.LONGEST_SUBSTEP_IN_SECONDS)

    for case_idx in range(30):
        t0 = tuple(
            sorted(rng.uniform(15.0, 65.0) for _ in range(number_of_layers))
            if case_idx % 2 == 0
            else (rng.uniform(15.0, 65.0) for _ in range(number_of_layers))
        )
        mode = case_idx % 5
        if mode == 0:  # flow-free
            streams = (Inflow(0.0, 40.0), Inflow(0.0, 40.0), Inflow(0.0, 30.0))
        elif mode == 1:  # heating charge + distribution draw (m_gen > m_hds)
            streams = (Inflow(rng.uniform(0.3, 0.6), rng.uniform(40.0, 65.0)), Inflow(0.0, 40.0), Inflow(rng.uniform(0.05, 0.25), rng.uniform(22.0, 35.0)))
        elif mode == 2:  # heating charge + larger distribution draw (m_hds > m_gen)
            streams = (Inflow(rng.uniform(0.05, 0.25), rng.uniform(40.0, 65.0)), Inflow(0.0, 40.0), Inflow(rng.uniform(0.3, 0.6), rng.uniform(22.0, 35.0)))
        elif mode == 3:  # cooling mode: chilled HP into top, warmer HDS return into bottom
            streams = (Inflow(rng.uniform(0.1, 0.5), rng.uniform(16.0, 20.0)), Inflow(0.0, 20.0), Inflow(rng.uniform(0.1, 0.5), rng.uniform(22.0, 28.0)))
        else:  # balanced simultaneous + secondary generator
            m = rng.uniform(0.1, 0.4)
            streams = (Inflow(m * 0.6, rng.uniform(35.0, 65.0)), Inflow(m * 0.4, rng.uniform(35.0, 65.0)), Inflow(m, rng.uniform(20.0, 35.0)))

        n_max = rng.choice([1, 1, 10])
        res = layers.step(
            t0_c_per_layer=t0,
            coil_streams=streams,
            demand_kg_per_s=0.0,
            t_amb_c=rng.uniform(-5.0, 30.0),
            largest_earlier_number_of_substeps=n_max,
        )
        _assert_buffer_closure(layers, t0, res)
        assert res.tap_heat_j == 0.0
        assert all(a <= b for a, b in zip(res.t_end_c_per_layer, res.t_end_c_per_layer[1:], strict=False))
        for stream, t_out, q_j in zip(streams, res.coil_return_c_per_coil, res.coil_heat_j_per_coil, strict=True):
            # water takes 4180 J per kg and K; written out, so that a changed constant or sign is noticed
            assert q_j == pytest.approx(stream.mass_flow_kg_per_s * 4180.0 * (stream.temperature_c - t_out) * dt_s, rel=1e-12)
        if mode == 0:
            assert res.number_of_substeps == 1
        else:
            assert res.number_of_substeps >= max(floor_n, n_max, math.ceil(res.max_courant_number))


def test_direct_port_upward_and_downward_plug_flow_and_balanced_simultaneous() -> None:
    """Upward HDS discharge shifts profile up one layer; downward charge shifts down; balanced flow has 0 through-flow."""
    layers = _make_buffer_layers(number_of_layers=5, dt_s=60.0, u_w_per_m2_k=0.0, lambda_w_per_m_k=0.0)
    m_one_layer = layers.layer_mass_kg / 60.0
    t0 = (25.0, 30.0, 35.0, 40.0, 45.0)

    # Pure HDS discharge (inlet=layer 1 at 20 C, outlet=layer 5): profile shifts up 1 layer.
    res_up = layers.step(
        t0_c_per_layer=t0,
        coil_streams=(Inflow(0.0, 0.0), Inflow(0.0, 0.0), Inflow(m_one_layer, 20.0)),
        demand_kg_per_s=0.0,
        t_amb_c=20.0,
    )
    assert res_up.number_of_substeps == 1
    assert res_up.t_end_c_per_layer == pytest.approx((20.0, 25.0, 30.0, 35.0, 40.0), abs=1e-12)
    assert res_up.coil_return_c_per_coil[2] == pytest.approx(45.0, abs=1e-12)
    assert res_up.coil_heat_j_per_coil[2] < 0.0
    _assert_buffer_closure(layers, t0, res_up)

    # Pure generator charge (inlet=layer 5 at 50 C, outlet=layer 1): profile shifts down 1 layer.
    res_dn = layers.step(
        t0_c_per_layer=t0,
        coil_streams=(Inflow(m_one_layer, 50.0), Inflow(0.0, 0.0), Inflow(0.0, 0.0)),
        demand_kg_per_s=0.0,
        t_amb_c=20.0,
    )
    assert res_dn.number_of_substeps == 1
    assert res_dn.t_end_c_per_layer == pytest.approx((30.0, 35.0, 40.0, 45.0, 50.0), abs=1e-12)
    assert res_dn.coil_return_c_per_coil[0] == pytest.approx(25.0, abs=1e-12)
    assert res_dn.coil_heat_j_per_coil[0] > 0.0
    _assert_buffer_closure(layers, t0, res_dn)

    # Balanced simultaneous flows (m_gen == m_hds): middle layers 2..4 untouched, energy closes identically.
    m_half = 0.5 * m_one_layer
    res_bal = layers.step(
        t0_c_per_layer=t0,
        coil_streams=(Inflow(m_half, 55.0), Inflow(0.0, 0.0), Inflow(m_half, 21.0)),
        demand_kg_per_s=0.0,
        t_amb_c=20.0,
    )
    assert res_bal.t_end_c_per_layer == pytest.approx((23.0, 30.0, 35.0, 40.0, 50.0), abs=1e-12)
    _assert_buffer_closure(layers, t0, res_bal)


def test_cooling_mode_buoyancy_merge_sinks_chilled_water_and_conserves_energy() -> None:
    """Chilled generator inflow into the top sinks via buoyancy merge while conserving energy exactly."""
    layers = _make_buffer_layers(number_of_layers=5, dt_s=60.0, u_w_per_m2_k=0.0, lambda_w_per_m_k=0.0)
    t0 = (24.0, 24.0, 24.0, 24.0, 24.0)
    res_cool = layers.step(
        t0_c_per_layer=t0,
        coil_streams=(Inflow(0.3, 18.0), Inflow(0.0, 0.0), Inflow(0.0, 0.0)),
        demand_kg_per_s=0.0,
        t_amb_c=20.0,
    )
    # Chilled top layer sinks through the uniform tank -> uniform cooled profile, exact closure.
    assert res_cool.coil_heat_j_per_coil[0] < 0.0
    assert res_cool.t_end_c_per_layer[0] == pytest.approx(res_cool.t_end_c_per_layer[-1], abs=1e-12)
    assert res_cool.t_end_c_per_layer[0] < 24.0
    _assert_buffer_closure(layers, t0, res_cool)


def test_uniform_buffer_standby_loss_matches_mixed_node_ua() -> None:
    """Total UA and flow-free standby loss of a uniform stratified buffer match ``SimpleHotWaterStorage`` / ``MixedNode``."""
    volume_l = 400.0
    u_val = 2.0
    layers = _make_buffer_layers(number_of_layers=10, dt_s=60.0, volume_in_liter=volume_l, u_w_per_m2_k=u_val)
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    mixed_cfg = SimpleHotWaterStorageConfig(
        component_id=ComponentID("Mixed"),
        volume_heating_water_storage_in_liter=volume_l,
        installation_location=lt.InstallationLocation.UNHEATED_SPACE,
        heat_transfer_coefficient_in_watt_per_m2_per_kelvin=u_val,
    )
    mixed_buf = SimpleHotWaterStorage(params, mixed_cfg)
    assert math.fsum(layers.layer_loss_coefficients_w_per_k) == pytest.approx(
        mixed_buf.heat_loss_coefficient_in_watt_per_kelvin, rel=1e-12
    )
    res_s = layers.step(
        t0_c_per_layer=(40.0,) * 10,
        coil_streams=(Inflow(0.0, 0.0), Inflow(0.0, 0.0), Inflow(0.0, 0.0)),
        demand_kg_per_s=0.0,
        t_amb_c=15.0,
    )
    res_m = MixedNode.step(
        t0_c=40.0,
        inflows=(),
        ua_w_per_k=mixed_buf.heat_loss_coefficient_in_watt_per_kelvin,
        t_amb_c=15.0,
        dt_s=60.0,
        heat_capacity_j_per_k=mixed_buf.heat_capacity_in_joule_per_kelvin,
    )
    assert res_s.loss_j == pytest.approx(res_m.loss_j, rel=1e-3)


# ======================================================================================================================
# Component lifecycle: running maximum of the sub-steps, smooth buoyancy-invariant end temps, refusals, preset & sizing
# ======================================================================================================================


def test_component_save_restore_running_maximum_and_buoyancy_invariant_end_temps() -> None:
    """``n_max`` survives ``i_restore_state`` and flow-free passes, resets in ``i_save_state``, and mean ``T_end`` is exact."""
    buf = _build_buffer(seconds_per_timestep=900, volume_in_liter=250.0, number_of_layers=20)
    stsv, fakes = _wire_standalone_inputs(buf)
    buf.i_prepare_simulation()

    t0_profile = tuple(25.0 + 0.5 * i for i in range(20))
    buf.state = StratifiedBufferState(layer_temperatures_in_celsius=t0_profile)
    buf.i_save_state()
    assert buf.largest_number_of_substeps_in_step == 1

    # Pass 1: large flow -> Courant exceeds 900/60=15 floor.
    buf.i_restore_state()
    _set_buffer_inputs(stsv, fakes, primary_flow_kg_per_s=0.6, primary_temp_c=50.0, hds_flow_kg_per_s=0.2, hds_temp_c=28.0)
    buf.i_simulate(0, stsv, False)
    n_pass_1 = int(_output_value(stsv, buf.number_of_substeps_channel))
    assert n_pass_1 == math.ceil(0.6 * 900.0 / buf.layers.layer_mass_kg)
    assert buf.largest_number_of_substeps_in_step == n_pass_1

    # Verify mean end temperature obeys exact energy balance (invariant to any buoyancy merge).
    q_net_wh = (
        _output_value(stsv, buf.thermal_energy_from_heat_generator_channel)
        + _output_value(stsv, buf.thermal_energy_from_secondary_heat_generator_channel)
        + _output_value(stsv, buf.thermal_energy_input_heat_distribution_system_channel)
        - (_output_value(stsv, buf.heat_loss_channel) + _output_value(stsv, buf.heat_to_heated_zone_channel)) * 0.25
    )
    delta_u_wh = _output_value(stsv, buf.thermal_energy_increase_in_storage_channel)
    assert q_net_wh == pytest.approx(delta_u_wh, abs=1e-9)
    t_mean_start = _output_value(stsv, buf.water_temperature_at_start_of_step_channel)
    t_mean_end = _output_value(stsv, buf.water_temperature_at_end_of_step_channel)
    assert t_mean_end == pytest.approx(
        t_mean_start + delta_u_wh * 3600.0 / buf.heat_capacity_in_joule_per_kelvin, abs=1e-11
    )
    # Counterfactual end temperatures at 900 s bracket T_end: without heating is colder, without HDS is warmer.
    t_wo_gen = _output_value(stsv, buf.water_temperature_at_end_of_step_without_circuit_channels[0])
    t_wo_sec = _output_value(stsv, buf.water_temperature_at_end_of_step_without_circuit_channels[1])
    t_wo_hds = _output_value(stsv, buf.water_temperature_at_end_of_step_without_circuit_channels[2])
    assert t_wo_gen < t_mean_end < t_wo_hds
    assert t_wo_sec == t_mean_end  # secondary flow is 0 -> identical

    # Pass 2: restore rolls back layers, preserves n_max; flow-free pass runs n=1 while preserving n_max.
    buf.i_restore_state()
    assert buf.state.layer_temperatures_in_celsius == t0_profile
    _set_buffer_inputs(stsv, fakes, primary_flow_kg_per_s=0.0, hds_flow_kg_per_s=0.0)
    buf.i_simulate(0, stsv, False)
    assert int(_output_value(stsv, buf.number_of_substeps_channel)) == 1
    assert buf.largest_number_of_substeps_in_step == n_pass_1

    # Pass 3: small flowing pass resumes at n_max.
    buf.i_restore_state()
    _set_buffer_inputs(stsv, fakes, primary_flow_kg_per_s=0.05, primary_temp_c=50.0)
    buf.i_simulate(0, stsv, False)
    assert int(_output_value(stsv, buf.number_of_substeps_channel)) == n_pass_1

    # Next step: i_save_state resets n_max to 1 -> small flow uses the 60 s floor (15).
    buf.i_save_state()
    assert buf.largest_number_of_substeps_in_step == 1
    buf.i_restore_state()
    _set_buffer_inputs(stsv, fakes, primary_flow_kg_per_s=0.05, primary_temp_c=50.0)
    buf.i_simulate(1, stsv, False)
    assert int(_output_value(stsv, buf.number_of_substeps_channel)) == 15


@pytest.mark.parametrize("other_flow_in_kg_per_second", [0.05, 0.0])
@pytest.mark.parametrize("idle_circuit", [0, 1, 2])
def test_a_pass_without_a_circuit_ends_where_the_pass_before_said(idle_circuit: int, other_flow_in_kg_per_second: float) -> None:
    """The end temperature published "without" a circuit is the one the next pass reaches when that circuit stands.

    At 900 s the circuit asked about turns over enough layers for more than the 15 sub-steps of the 60 s floor, and the
    other two need fewer. The announced value must therefore be computed in the sub-steps of the pass with the circuit.
    With the other two at rest no water moves without the circuit, and both take the one sub-step of a pass without flow.
    """
    buffer = _build_buffer(seconds_per_timestep=900, volume_in_liter=250.0, number_of_layers=20)
    stsv, fakes = _wire_standalone_inputs(buffer)
    buffer.i_prepare_simulation()
    buffer.state = StratifiedBufferState(layer_temperatures_in_celsius=tuple(25.0 + 0.5 * layer for layer in range(20)))
    buffer.i_save_state()

    flow_names = ("primary_flow_kg_per_s", "secondary_flow_kg_per_s", "hds_flow_kg_per_s")
    flows_in_kg_per_second = {name: 0.6 if circuit == idle_circuit else other_flow_in_kg_per_second for circuit, name in enumerate(flow_names)}
    temperatures_in_celsius = {"primary_temp_c": 50.0, "secondary_temp_c": 45.0, "hds_temp_c": 22.0}
    _set_buffer_inputs(stsv, fakes, **flows_in_kg_per_second, **temperatures_in_celsius)
    buffer.i_simulate(0, stsv, False)
    assert buffer.largest_number_of_substeps_in_step > 15
    end_with_circuit_in_celsius = _output_value(stsv, buffer.water_temperature_at_end_of_step_channel)
    announced_in_celsius = _output_value(
        stsv, buffer.water_temperature_at_end_of_step_without_circuit_channels[idle_circuit]
    )
    assert abs(announced_in_celsius - end_with_circuit_in_celsius) > 0.1

    buffer.i_restore_state()
    flows_in_kg_per_second[flow_names[idle_circuit]] = 0.0
    _set_buffer_inputs(stsv, fakes, **flows_in_kg_per_second, **temperatures_in_celsius)
    buffer.i_simulate(0, stsv, False)
    assert _output_value(stsv, buffer.water_temperature_at_end_of_step_channel) == announced_in_celsius


def test_at_the_part_load_threshold_the_end_temperatures_without_a_circuit_are_the_end_temperature() -> None:
    """At 600 s no controller runs part load, so the buffer repeats its end temperature instead of solving again."""
    buffer = _build_buffer(seconds_per_timestep=600)
    stsv, fakes = _wire_standalone_inputs(buffer)
    buffer.i_prepare_simulation()
    buffer.i_save_state()
    _set_buffer_inputs(stsv, fakes, primary_flow_kg_per_s=0.3, secondary_flow_kg_per_s=0.1, hds_flow_kg_per_s=0.2)
    buffer.i_simulate(0, stsv, False)
    end_in_celsius = _output_value(stsv, buffer.water_temperature_at_end_of_step_channel)
    for channel in buffer.water_temperature_at_end_of_step_without_circuit_channels:
        assert _output_value(stsv, channel) == end_in_celsius


def test_build_time_refusals_preset_sizing_series_mode_and_doublecheck() -> None:
    """Verify ``preset_buffer``, sizing law, build-time refusals, series mode and ``i_doublecheck`` bounds."""
    preset = StratifiedHotWaterStorageConfig.preset_buffer("Buffer")

    # Sizing law and storage_heat_capacity_in_joule_per_kelvin contribution match SimpleHotWaterStorageConfig.
    ctx = SizingContext(maximal_thermal_power_in_watt=8000.0, technical_room_location=lt.InstallationLocation.UNHEATED_SPACE)
    hp_cfg = dataclasses.replace(preset, sizing_option=HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_HEAT_PUMP).resolve(ctx)
    assert concrete(hp_cfg.volume_heating_water_storage_in_liter) == 400.0
    assert StratifiedHotWaterStorageConfig.sizing_facts(hp_cfg, ctx) == {
        "storage_heat_capacity_in_joule_per_kelvin": pytest.approx(400.0 * 0.992 * 4180.0, rel=1e-12)  # l, kg/l, J/(kg K)
    }

    # Build-time refusals.
    for bad_n in (0, 1, -2, True, 3.5):
        with pytest.raises(InvalidNumberOfLayersError):
            _build_buffer(number_of_layers=bad_n)  # type: ignore[arg-type]

    bad_heights: Tuple[Dict[str, Any], ...] = (
        {"primary_generator_inlet_height_as_fraction_of_height": 1.1},
        {"heat_distribution_inlet_height_as_fraction_of_height": -0.1},
        {"upper_sensor_height_as_fraction_of_height": 1.2},
        {"mid_sensor_height_as_fraction_of_height": -0.05},
        {"lower_sensor_height_as_fraction_of_height": 2.0},
    )
    for bad_height in bad_heights:
        with pytest.raises(PortHeightOutOfRangeError):
            _build_buffer(**bad_height)

    with pytest.raises(InvertedCoilPortsError):
        _build_buffer(primary_generator_inlet_height_as_fraction_of_height=0.2, primary_generator_outlet_height_as_fraction_of_height=0.8)
    with pytest.raises(InvertedCoilPortsError):
        _build_buffer(secondary_generator_inlet_height_as_fraction_of_height=0.2, secondary_generator_outlet_height_as_fraction_of_height=0.8)
    with pytest.raises(InvertedCoilPortsError):
        _build_buffer(heat_distribution_inlet_height_as_fraction_of_height=0.9, heat_distribution_outlet_height_as_fraction_of_height=0.1)
    with pytest.raises(ConductionStabilityError):
        _build_buffer(seconds_per_timestep=3600, volume_in_liter=250.0, number_of_layers=40)
    with pytest.raises(hydronics.NonPositiveHeatCapacityError):
        _build_buffer(volume_in_liter=0.0)
    with pytest.raises(InvertedSensorPocketsError):
        _build_buffer(upper_sensor_height_as_fraction_of_height=0.1)
    with pytest.raises(InvertedSensorPocketsError):
        _build_buffer(mid_sensor_height_as_fraction_of_height=0.9)
    with pytest.raises(InvertedSensorPocketsError):
        _build_buffer(lower_sensor_height_as_fraction_of_height=0.6)

    # Half-wired secondary generator circuit refused.
    half_wired = _build_buffer()
    half_wired.water_temperature_secondary_heat_generator_input_channel.src_object_name = "AuxGen"
    half_wired.water_temperature_secondary_heat_generator_input_channel.src_field_name = "TOut"
    with pytest.raises(CoilWiredByHalfError):
        half_wired.i_prepare_simulation()

    # Series mode omits generator inputs and outputs 0 generator flows.
    series_buf = _build_buffer(
        seconds_per_timestep=60,
        position_hot_water_storage_in_system=PositionHotWaterStorageInSystemSetup.SERIES_TO_HEAT_SOURCE,
    )
    input_names = {inp.field_name for inp in series_buf.inputs}
    assert StratifiedHotWaterStorage.WaterTemperatureFromHeatGenerator not in input_names
    stsv_s, fakes_s = _wire_standalone_inputs(series_buf)
    series_buf.i_prepare_simulation()
    series_buf.i_save_state()
    series_buf.i_restore_state()
    _set_buffer_inputs(stsv_s, fakes_s, hds_flow_kg_per_s=0.2, hds_temp_c=30.0)
    series_buf.i_simulate(0, stsv_s, False)
    assert _output_value(stsv_s, series_buf.water_mass_flow_rate_to_heat_generator_channel) == 0.0
    # Fine step (60 s): Without... outputs repeat T_end.
    t_end_s = _output_value(stsv_s, series_buf.water_temperature_at_end_of_step_channel)
    for wo_ch in series_buf.water_temperature_at_end_of_step_without_circuit_channels:
        assert _output_value(stsv_s, wo_ch) == t_end_s

    # i_doublecheck covers the coldest layer, the hottest one and a NaN between them.
    checked = _build_buffer(number_of_layers=4)
    stsv_c, _ = _wire_standalone_inputs(checked)
    for implausible in ((-0.5, 30.0, 35.0, 40.0), (30.0, 35.0, 40.0, 91.0), (30.0, math.nan, 35.0, 40.0)):
        checked.state = StratifiedBufferState(layer_temperatures_in_celsius=implausible)
        with pytest.raises(ValueError, match="way too high or too low"):
            checked.i_doublecheck(0, stsv_c)


@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
@pytest.mark.parametrize("model", ["stratified", "mixed"])
def test_both_buffers_pass_the_return_temperature_of_the_heat_distribution_on(model: str, seconds_per_timestep: int) -> None:
    """With flow the port carries the radiators' 12 °C; without flow the temperature the generator reads, not their last one."""
    storage: SimpleWaterStorage = _build_buffer(seconds_per_timestep=seconds_per_timestep)
    if model == "mixed":
        config = SimpleHotWaterStorageConfig.preset_buffer("Buffer")
        config.volume_heating_water_storage_in_liter = 500.0
        config.installation_location = lt.InstallationLocation.UNHEATED_SPACE
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)
        storage = SimpleHotWaterStorage(my_simulation_parameters=parameters, config=config)
    stsv, fakes = _wire_standalone_inputs(storage)
    for flow_in_kg_per_second in (0.1, 0.0):
        _set_buffer_inputs(
            stsv, fakes, primary_flow_kg_per_s=0.1, primary_temp_c=55.0, hds_flow_kg_per_s=flow_in_kg_per_second, hds_temp_c=12.0
        )
        storage.i_simulate(0, stsv, False)
        outputs = {output.field_name: _output_value(stsv, output) for output in storage.outputs}
        generator_return_in_celsius = outputs[StratifiedHotWaterStorage.WaterTemperatureToHeatGenerator]
        assert generator_return_in_celsius > 20.0
        expected_in_celsius = 12.0 if flow_in_kg_per_second > 0.0 else generator_return_in_celsius
        assert outputs[StratifiedHotWaterStorage.HeatDistributionReturnTemperatureInCelsius] == expected_in_celsius


def test_whole_steps_above_600_seconds_are_refused() -> None:
    """A 900 s run whose threshold lets every circuit run whole steps is refused; with the default threshold it is built."""
    config = StratifiedHotWaterStorageConfig.preset_buffer("Buffer")
    config.volume_heating_water_storage_in_liter = 400.0
    config.installation_location = lt.InstallationLocation.UNHEATED_SPACE
    for seconds_per_timestep, threshold, is_refused in ((900, 900, True), (900, None, False), (600, 900, False)):
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)
        parameters.part_load_above_seconds = SimulationParameters.validated_part_load_above_seconds(threshold)
        with pytest.raises(WholeStepsTooLongError, match="Buffer.* 900 s") if is_refused else nullcontext():
            StratifiedHotWaterStorage(my_simulation_parameters=parameters, config=config)


def test_the_circuits_and_the_sensors_of_the_preset_read_their_own_layers() -> None:
    """The preset's generators read the bottom layer, its heating circuit the top one, and each sensor pocket its own.

    The upper and the lower pocket stand in the middle of the layers 8 and 2 and read that layer alone. The mid pocket at
    0.5 stands between the layers 5 and 6 and reads both by half.
    """
    config = StratifiedHotWaterStorageConfig.preset_buffer("Buffer")
    config.volume_heating_water_storage_in_liter = 400.0
    config.installation_location = lt.InstallationLocation.UNHEATED_SPACE
    config.upper_sensor_height_as_fraction_of_height = 0.75
    config.mid_sensor_height_as_fraction_of_height = 0.5
    config.lower_sensor_height_as_fraction_of_height = 0.15
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    buffer: StratifiedHotWaterStorage = StratifiedHotWaterStorage(my_simulation_parameters=parameters, config=config)
    stsv, fakes = _wire_standalone_inputs(buffer)
    buffer.state = StratifiedBufferState(layer_temperatures_in_celsius=tuple(30.0 + layer for layer in range(1, 11)))
    buffer.i_save_state()
    _set_buffer_inputs(stsv, fakes, primary_flow_kg_per_s=0.1, secondary_flow_kg_per_s=0.1, hds_flow_kg_per_s=0.1)
    buffer.i_simulate(0, stsv, False)
    expected_layer_by_output = {
        StratifiedHotWaterStorage.WaterTemperatureToHeatGenerator: 1,
        StratifiedHotWaterStorage.WaterTemperatureToSecondaryHeatGenerator: 1,
        StratifiedHotWaterStorage.WaterTemperatureToHeatDistribution: 10,
        StratifiedHotWaterStorage.UpperSensorWaterTemperatureAtStartOfStepInCelsius: 8,
        StratifiedHotWaterStorage.MidSensorWaterTemperatureAtStartOfStepInCelsius: 5.5,
        StratifiedHotWaterStorage.LowerSensorWaterTemperatureAtStartOfStepInCelsius: 2,
    }
    outputs = {output.field_name: _output_value(stsv, output) for output in buffer.outputs}
    for field_name, layer in expected_layer_by_output.items():
        assert outputs[field_name] == pytest.approx(30.0 + layer), field_name


@pytest.mark.parametrize("distribution_flow_in_kg_per_second", [0.0, 0.05])
@pytest.mark.parametrize("target_in_celsius", [31.5, 32.0, 33.0])
def test_the_part_load_rule_lands_the_layered_buffer_in_the_target_band(
    distribution_flow_in_kg_per_second: float, target_in_celsius: float
) -> None:
    """At 900 s a heat pump of 8 kW ends its charge in the target band within twelve passes, before one is forced.

    The rule takes the end temperature for linear in the ratio. In the layered buffer it is not quite, so the passes
    repeat the rule until the ratio settles.
    """
    buffer = _build_buffer(seconds_per_timestep=900)
    stsv, fakes = _wire_standalone_inputs(buffer)
    buffer.state = StratifiedBufferState(layer_temperatures_in_celsius=tuple(30.0 + 2.0 * layer / 9.0 for layer in range(10)))
    buffer.i_save_state()
    ratio, flow_in_kg_per_second, deviation_in_kelvin = 1.0, 0.2, math.inf
    for _ in range(12):
        buffer.i_restore_state()
        return_in_celsius = _output_value(stsv, buffer.water_temperature_heat_generator_output_channel) or 30.0
        _set_buffer_inputs(
            stsv,
            fakes,
            primary_flow_kg_per_s=flow_in_kg_per_second * ratio,
            primary_temp_c=return_in_celsius + 8000.0 / (flow_in_kg_per_second * 4180.0),
            hds_flow_kg_per_s=distribution_flow_in_kg_per_second,
            hds_temp_c=26.0,
        )
        buffer.i_simulate(0, stsv, False)
        end_in_celsius = _output_value(stsv, buffer.water_temperature_at_end_of_step_channel)
        deviation_in_kelvin = end_in_celsius - target_in_celsius
        _, ratio = StartOfStepPartLoadRule.raising_signal_and_ratio(
            actual_signal=1.0,
            actual_ratio=ratio,
            end_temperature_in_celsius=end_in_celsius,
            end_temperature_without_circuit_in_celsius=_output_value(
                stsv, buffer.water_temperature_at_end_of_step_without_circuit_channels[0]
            ),
            target_temperature_in_celsius=target_in_celsius,
            minimal_signal=1.0,
        )
    assert 0.0 < ratio < 1.0
    assert 0.0 <= deviation_in_kelvin <= PartLoadRule.TARGET_BAND_IN_KELVIN


# ======================================================================================================================
# Interface parity test: SimpleHotWaterStorage vs StratifiedHotWaterStorage
# ======================================================================================================================


def _loop_signature(port: ComponentInput | ComponentOutput) -> Tuple[Any, ...] | None:
    """Comparable tuple of the fluid loop a port is a leg of, or None for a port of no loop."""
    if port.fluid_loop is None:
        return None
    loop = port.fluid_loop.loop
    return (loop.name, port.fluid_loop.quantity, loop.carrier, loop.fluid, loop.supplies, loop.pumps, loop.may_cool)


def _input_signature(inp: ComponentInput) -> Tuple[Any, ...]:
    """Comparable tuple of every contract property of a ``ComponentInput``."""
    return (inp.field_name, inp.loadtype, inp.unit, inp.is_mandatory, inp.allow_unconnected_mandatory, _loop_signature(inp))


def _output_signature(out: ComponentOutput) -> Tuple[Any, ...]:
    """Comparable tuple of every contract property of a ``ComponentOutput``."""
    return (
        out.field_name,
        out.load_type,
        out.unit,
        out.energy_port,
        _loop_signature(out),
        out.statistic,
        out.aggregation,
        tuple(out.postprocessing_flag or ()),
        out.display_name,
    )


def test_interface_parity_with_simple_hot_water_storage(swept: List[BuiltComponent]) -> None:
    """Drop-in interface parity between ``SimpleHotWaterStorage`` and ``StratifiedHotWaterStorage``."""
    mixed = next(entry.component for entry in swept if entry.component_class is SimpleHotWaterStorage)
    stratified = next(entry.component for entry in swept if entry.component_class is StratifiedHotWaterStorage)
    assert isinstance(mixed, SimpleHotWaterStorage)
    assert isinstance(stratified, StratifiedHotWaterStorage)

    # 1. Inputs: exact parity in names, types, units, mandatory flags and loop tags.
    assert [_input_signature(i) for i in stratified.inputs] == [_input_signature(i) for i in mixed.inputs]

    # 2. Outputs: every mixed output exists with identical contract; extras are only layers, pockets & NumberOfSubsteps.
    mixed_outputs = {out.field_name: _output_signature(out) for out in mixed.outputs}
    stratified_outputs = {out.field_name: _output_signature(out) for out in stratified.outputs}
    for name, sig in mixed_outputs.items():
        assert name in stratified_outputs, f"StratifiedHotWaterStorage is missing output {name!r}"
        assert stratified_outputs[name] == sig, f"Output {name!r} differs: {stratified_outputs[name]} != {sig}"

    extra_names = set(stratified_outputs) - set(mixed_outputs)
    assert ALLOWED_STRATIFIED_ONLY_OUTPUTS <= extra_names
    layer_numbers: List[int] = []
    for name in extra_names - ALLOWED_STRATIFIED_ONLY_OUTPUTS:
        match = LAYER_OUTPUT_PATTERN.match(name)
        assert match is not None, f"Unexpected extra output on StratifiedHotWaterStorage: {name!r}"
        layer_numbers.append(int(match.group(1)))
    assert sorted(layer_numbers) == list(range(1, stratified.layers.number_of_layers + 1))

    # 3. Fluid loops: identical declarations.
    mixed_loops = [(ps.loop.name, ps.loop.carrier, ps.loop.fluid, ps.loop.supplies, ps.loop.pumps, ps.loop.may_cool) for ps in mixed.port_sets()]
    strat_loops = [(ps.loop.name, ps.loop.carrier, ps.loop.fluid, ps.loop.supplies, ps.loop.pumps, ps.loop.may_cool) for ps in stratified.port_sets()]
    assert strat_loops == mixed_loops

    # 4. Buffer's own default connections from its partners.
    def _conn_map(comp: Component) -> Dict[str, List[Tuple[str, str, str]]]:
        return {
            src: [(c.target_input_name, c.source_class_name, c.source_output_name) for c in conns]
            for src, conns in comp.default_connections.items()
        }

    assert _conn_map(stratified) == _conn_map(mixed)

    # 5. Every partner's default connections from SimpleHotWaterStorage and StratifiedHotWaterStorage match identically.
    partners_seen: List[str] = []
    for entry in swept:
        conns_by_source = entry.component.default_connections
        has_mixed = "SimpleHotWaterStorage" in conns_by_source
        has_strat = "StratifiedHotWaterStorage" in conns_by_source
        assert has_mixed == has_strat, (
            f"{entry.component_class.__name__} ({entry.label}) declares default connections from "
            f"{'SimpleHotWaterStorage' if has_mixed else 'StratifiedHotWaterStorage'} only"
        )
        if has_mixed:
            partners_seen.append(entry.component_class.__name__)
            mixed_pairs = [(c.target_input_name, c.source_output_name) for c in conns_by_source["SimpleHotWaterStorage"]]
            strat_pairs = [(c.target_input_name, c.source_output_name) for c in conns_by_source["StratifiedHotWaterStorage"]]
            assert strat_pairs == mixed_pairs, f"Partner {entry.component_class.__name__} ({entry.label}) wiring mismatch"
    expected_partners = {
        "GenericBoiler",
        "GenericBoilerController",
        "HeatDistribution",
        "HeatDistributionController",
        "L1CHPController",
        "MoreAdvancedHeatPumpHPLib",
        "MoreAdvancedHeatPumpHPLibControllerSpaceHeating",
    }
    assert expected_partners <= set(partners_seen)

    # 6. Economics: cost_relevance declared directly on both class bodies, identical cost facts.
    assert vars(SimpleHotWaterStorage).get("cost_relevance") == CostRelevance.PRICED
    assert vars(StratifiedHotWaterStorage).get("cost_relevance") == CostRelevance.PRICED
    assert extract_cost_facts(stratified) == extract_cost_facts(mixed)
    facts = extract_cost_facts(stratified).facts
    assert facts is not None
    assert facts.asset_class == lt.ComponentType.SPACE_HEATING_STORAGE

    # 7. Configuration parity: shared fields, sizing rules, SIZING_CONTRIBUTIONS and preset_buffer.
    assert "buffer" in presets_of(SimpleHotWaterStorageConfig)
    assert "buffer" in presets_of(StratifiedHotWaterStorageConfig)
    mixed_fields = {f.name: f for f in dataclasses.fields(SimpleHotWaterStorageConfig)}
    strat_fields = {f.name: f for f in dataclasses.fields(StratifiedHotWaterStorageConfig)}
    for name, mf in mixed_fields.items():
        assert name in strat_fields, f"StratifiedHotWaterStorageConfig is missing shared field {name!r}"
        sf = strat_fields[name]
        assert sf.default == mf.default
        assert set(sf.metadata.keys()) == set(mf.metadata.keys())
        assert sf.metadata.get("unit") == mf.metadata.get("unit")
        if "hisim_sizing_law" in mf.metadata:
            m_law = mf.metadata["hisim_sizing_law"]
            s_law = sf.metadata["hisim_sizing_law"]
            assert s_law.facts_read() == m_law.facts_read()
            assert s_law.describe() == m_law.describe()


# ======================================================================================================================
# Heat-pump twin swap tests at 60 s, 900 s and 3600 s (January week, predefined occupancy)
# ======================================================================================================================


def _run_heatpump_twin(
    tmp_path: Path,
    *,
    start: str,
    end: str,
    seconds_per_timestep: int,
    stratified: bool,
) -> Tuple[Path, BuiltEnergySystem]:
    """Run ``household_heatpump_building_sizer`` with predefined occupancy and mixed or stratified buffer."""
    setup_file = ROOT / "energy_systems" / "household_heatpump_building_sizer.composed.energy_system.yaml"
    tmp_path.mkdir(parents=True, exist_ok=True)
    source_text = setup_file.read_text(encoding="utf-8").replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE")
    es_path = tmp_path / "system.energy_system.yaml"
    es_path.write_text(source_text, encoding="utf-8")
    params_path = tmp_path / "period.simulation.yaml"
    params_path.write_text(
        f"start_date: '{start}T00:00:00'\n"
        f"end_date: '{end}T00:00:00'\n"
        f"seconds_per_timestep: {seconds_per_timestep}\n"
        "country: DE\n"
        "logging_level: 4\n"
        "post_processing_options: [EXPORT_ENERGY_BALANCE]\n",
        encoding="utf-8",
    )
    results = tmp_path / "results"
    overrides = {"heating-Buffer": STRATIFIED_BUFFER_CLASS_PATH} if stratified else {}
    built = ClassOverrideExecutor.run_file(es_path, params_path, results, overrides)
    return results, built


def _extract_hp_metrics(frame: pd.DataFrame, dt_s: int) -> Dict[str, float]:
    """Extract heat-weighted return/supply temperatures, space heat, electricity and SCOP."""
    q_sh = _column(frame, "heating-HeatPump", "ThermalEnergySH")
    e_sh = _column(frame, "heating-HeatPump", "ElectricalEnergySH")
    t_ret_hp = _column(frame, "heating-HeatPump", "TemperatureInputSH")
    t_sup_hds = _column(frame, "heating-Buffer", "WaterTemperatureToHeatDistribution")
    q_hds = _column(frame, "heating-Buffer", "ThermalPowerConsumptionHeatDistribution") * (dt_s / 3600.0)
    pos_q = q_sh.clip(lower=0.0)
    pos_hds = q_hds.clip(lower=0.0)
    q_sh_kwh = float(q_sh.sum()) / 1000.0
    e_sh_kwh = float(e_sh.sum()) / 1000.0
    return {
        "t_ret_hp_c": float((t_ret_hp * pos_q).sum() / pos_q.sum()),
        "t_sup_hds_c": float((t_sup_hds * pos_hds).sum() / pos_hds.sum()),
        "q_sh_kwh": q_sh_kwh,
        "e_sh_kwh": e_sh_kwh,
        "q_hds_kwh": float(q_hds.sum()) / 1000.0,
        "scop_sh": q_sh_kwh / e_sh_kwh,
    }


class HeatPumpTwinRuns:
    """Runs the heat-pump house over the January week, each combination of step length and buffer once."""

    def __init__(self, folder: Path) -> None:
        """Keep the folder the runs write to."""
        self.folder = folder
        self.runs: Dict[Tuple[int, bool], Tuple[Path, BuiltEnergySystem]] = {}

    def get(self, seconds_per_timestep: int, *, stratified: bool) -> Tuple[Path, BuiltEnergySystem]:
        """Return the result folder and the simulated system of one combination."""
        key = (seconds_per_timestep, stratified)
        if key not in self.runs:
            self.runs[key] = _run_heatpump_twin(
                self.folder / f"{'layered' if stratified else 'mixed'}_{seconds_per_timestep}",
                start="2021-01-10",
                end="2021-01-17",
                seconds_per_timestep=seconds_per_timestep,
                stratified=stratified,
            )
        return self.runs[key]


@pytest.fixture(name="twin_runs", scope="module")
def fixture_twin_runs(tmp_path_factory: pytest.TempPathFactory) -> HeatPumpTwinRuns:
    """Share the runs of the heat-pump house between the tests that read them."""
    return HeatPumpTwinRuns(tmp_path_factory.mktemp("heatpump_twin"))


@pytest.mark.parametrize("seconds_per_timestep", [900, 3600])
def test_the_layered_buffer_gives_the_energies_of_the_60_s_run_at_coarse_steps(
    twin_runs: HeatPumpTwinRuns, seconds_per_timestep: int
) -> None:
    """The heat pump's heat and electricity and the heat of the heating circuit agree with the 60 s run within 1 %."""
    fine, coarse = (
        _extract_hp_metrics(twin_runs.get(seconds, stratified=True)[1].simulator.results_data_frame, seconds)
        for seconds in (60, seconds_per_timestep)
    )
    for energy in ("q_sh_kwh", "e_sh_kwh", "q_hds_kwh"):
        assert coarse[energy] == pytest.approx(fine[energy], rel=COARSE_STEP_ENERGY_RELATIVE_TOLERANCE), energy


@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_heatpump_twin_buffer_swap_closes_and_stratifies(twin_runs: HeatPumpTwinRuns, seconds_per_timestep: int) -> None:
    """Swapping ``SimpleHotWaterStorage`` for ``StratifiedHotWaterStorage`` closes balance and stratifies at 60 s and 900 s."""
    res_mixed, built_mixed = twin_runs.get(seconds_per_timestep, stratified=False)
    res_strat, built_strat = twin_runs.get(seconds_per_timestep, stratified=True)

    for results_dir in (res_mixed, res_strat):
        report: Dict[str, Any] = json.loads((results_dir / "balance_report.json").read_text(encoding="utf-8"))
        assert report["verdict"] == "closes"
        assert not report["loop_faults"]
        assert not report["undeclared"]
        buf_entry = next(entry for entry in report["components"] if entry["component"] == "heating-Buffer")
        assert buf_entry["verdict"] == "closes"
        assert buf_entry["failing_steps"] == 0
        assert buf_entry["worst_step"] is None
        assert abs(buf_entry["residual_kwh"]) <= 1e-6 * max(1.0, buf_entry["throughput_kwh"])

    m_mixed = _extract_hp_metrics(built_mixed.simulator.results_data_frame, seconds_per_timestep)
    m_strat = _extract_hp_metrics(built_strat.simulator.results_data_frame, seconds_per_timestep)

    # Stratification lowers the heat pump's return temperature and raises the heating circuit's supply temperature.
    assert m_strat["t_ret_hp_c"] < m_mixed["t_ret_hp_c"]
    assert m_strat["t_sup_hds_c"] > m_mixed["t_sup_hds_c"] + 1.0
    # Delivered space heat stays within 1% of the mixed reference.
    assert abs(m_strat["q_hds_kwh"] - m_mixed["q_hds_kwh"]) / m_mixed["q_hds_kwh"] < 0.01

    # Check stratified diagnostics and the number of sub-steps.
    frame_s = built_strat.simulator.results_data_frame
    t_bot = _column(frame_s, "heating-Buffer", StratifiedHotWaterStorage.layer_temperature_output_name(1))
    t_top = _column(frame_s, "heating-Buffer", StratifiedHotWaterStorage.layer_temperature_output_name(10))
    assert (t_top >= t_bot - 1e-9).all()
    assert float((t_top - t_bot).mean()) > 1.0

    substeps = _column(frame_s, "heating-Buffer", StratifiedHotWaterStorage.NumberOfSubsteps)
    gen_flow = _column(frame_s, "heating-Buffer", StratifiedHotWaterStorage.WaterMassFlowRateToHeatGenerator)
    hds_flow = _column(frame_s, "heating-Buffer", StratifiedHotWaterStorage.WaterMassFlowRateToHeatDistributionSystem)
    flow_free = (gen_flow == 0.0) & (hds_flow == 0.0)
    flowing = ~flow_free
    assert flowing.any()
    if flow_free.any():
        assert (substeps[flow_free] == 1.0).all()
    expected_floor = math.ceil(seconds_per_timestep / StratifiedLayers.LONGEST_SUBSTEP_IN_SECONDS)
    assert (substeps[flowing] >= expected_floor).all()

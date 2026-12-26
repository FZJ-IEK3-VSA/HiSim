"""Component, interface-parity, balance and coarse-step tests for ``StratifiedDHWStorage``.

Covers tests **T9**, **T12**, **T13** (and the component-level T7 save/restore driver) of
``roadmap/stratified_water_storage_spec.md`` §6:

* **T12 (interface parity)**: ``SimpleDHWStorage`` and ``StratifiedDHWStorage`` built from ``preset_standard`` via
  :class:`tests.component_sweep.ComponentSweep` agree on every input, output, fluid loop, energy port, default
  connection (in both directions across all swept components), ``cost_relevance``, economics adapter cost facts,
  and shared configuration fields/sizing rules; every extra output on ``StratifiedDHWStorage`` is a layer start
  temperature or ``NumberOfSubsteps``.
* **T7 (component driver)**: ``i_save_state`` / ``i_restore_state`` / ``i_simulate`` preserve the step's running
  maximum ``n_max`` across passes and flow-free passes while rolling back the layer state, reset ``n_max`` to 1 on
  the next step, and close the published energy balance on every pass.
* **T9 (balance report at 60 s and 900 s)**: switching ``DHWStorage`` to ``StratifiedDHWStorage`` in a full solar
  household closes the energy balance on every step (``verdict: closes``) and passes every fluid-loop check at both
  60 s and 900 s; the lower-pocket outputs match layer 1 on ``StratifiedDHWStorage`` and repeat the single node's
  temperatures bit-for-bit on ``SimpleDHWStorage``.
* **T13 (refusals, preset/sizing/economics & coarse-step twin run)**: build-time refusals (``N < 2``, out-of-range
  heights, inverted coil ports, unstable conduction at ``dt``, non-positive volume, half-wired secondary coil),
  temperature check on coldest and hottest layers, ``preset_standard`` / sizing law / economics checks, and a
  one-week 900 s run of ``household_heatpump_solar_thermal_building_sizer`` with ``StratifiedDHWStorage`` finishing
  without hitting the pass limit, closing every step, with ``NumberOfSubsteps == 1`` when flow-free and ``>= 15``
  when charging or drawing.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

import pandas as pd
import pytest

from hisim import hydronics, loadtypes as lt
from hisim.calculation_scope import CalculationScope
from hisim.component import Component, ComponentInput, ComponentOutput, SingleTimeStepValues
from hisim.components.simple_water_storage import CoilWiredByHalfError, SimpleDHWStorage, SimpleDHWStorageConfig, SimpleWaterStorage
from hisim.components.solar_thermal_system import SolarThermalSystem, SolarThermalSystemConfig, SolarThermalSystemController, SolarThermalSystemControllerConfig
from hisim.components.stratified_dhw_storage import (
    ConductionStabilityError,
    InvalidNumberOfLayersError,
    InvertedCoilPortsError,
    PortHeightOutOfRangeError,
    StratifiedDHWStorage,
    StratifiedDHWStorageConfig,
    StratifiedTankState,
)
from hisim.config import ComponentID, SizingContext, concrete, presets_of
from hisim.contracts.cost_facts import CostRelevance
from hisim.economics.adapter import extract_cost_facts
from hisim.energy_system.assemblies.record import ImportRecord
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.executor import BuiltEnergySystem, EnergySystemExecutor, SimulationParametersReader
from hisim.energy_system.groups import ExpansionRecord
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.model import EnergySystemFile
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.component_sweep import BuiltComponent, ComponentSweep

pytestmark = pytest.mark.base

ROOT = Path(__file__).resolve().parents[1]
LAYER_OUTPUT_PATTERN = re.compile(r"^WaterTemperatureOfLayer(\d+)AtStartOfStepInCelsius$")
STRATIFIED_CLASS_PATH = StratifiedDHWStorage.get_full_classname()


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


def _build_storage(
    seconds_per_timestep: int = 900,
    volume_in_liter: float = 250.0,
    number_of_layers: int = 10,
    **overrides: Any,
) -> StratifiedDHWStorage:
    """Build a standalone :class:`StratifiedDHWStorage` for unit-level component tests."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)
    config = StratifiedDHWStorageConfig(
        component_id=ComponentID(name="DHWStorage"),
        volume_heating_water_storage_in_liter=volume_in_liter,
        installation_location=lt.InstallationLocation.UNHEATED_SPACE,
        number_of_layers=number_of_layers,
        **overrides,
    )
    storage: StratifiedDHWStorage = StratifiedDHWStorage(my_simulation_parameters=parameters, config=config)
    return storage


def _wire_standalone_inputs(storage: SimpleWaterStorage) -> Tuple[SingleTimeStepValues, Dict[str, ComponentOutput]]:
    """Attach fake outputs to every input of a DHW storage and return ``(stsv, fake_outputs_by_field)``."""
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


def _set_storage_inputs(
    stsv: SingleTimeStepValues,
    fakes: Mapping[str, ComponentOutput],
    *,
    primary_flow_kg_per_s: float = 0.0,
    primary_temp_c: float = 65.0,
    secondary_flow_kg_per_s: float = 0.0,
    secondary_temp_c: float = 60.0,
    water_consumption_liter: float = 0.0,
    ambient_temp_c: float = 15.0,
) -> None:
    """Populate all inputs of a wired DHW storage on ``stsv``."""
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


def _output_value(stsv: SingleTimeStepValues, channel: ComponentOutput) -> float:
    """Return the scalar value written to ``channel`` in ``stsv``."""
    return float(stsv.values[channel.global_index])


def _column(frame: pd.DataFrame, component: str, field: str) -> pd.Series:
    """Return the single result column for ``component`` and ``field``."""
    prefix = f"{component} - {field} ["
    matches = [col for col in frame.columns if col.startswith(prefix)]
    assert len(matches) == 1, f"Expected 1 column matching {prefix!r}, got {matches!r}"
    return frame[matches[0]]


def _run_solar_setup(
    tmp_path: Path,
    setup_file: Path,
    *,
    start: str,
    end: str,
    seconds_per_timestep: int,
    class_overrides: Mapping[str, str],
) -> Tuple[Path, BuiltEnergySystem]:
    """Run a recorded energy-system file with ``class_overrides`` and ``EXPORT_ENERGY_BALANCE``."""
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
        "logging_level: 3\n"
        "post_processing_options: [EXPORT_ENERGY_BALANCE]\n",
        encoding="utf-8",
    )
    results = tmp_path / "results"
    built = ClassOverrideExecutor.run_file(es_path, params_path, results, class_overrides)
    return results, built


@pytest.fixture(name="swept", scope="module")
def fixture_swept() -> List[BuiltComponent]:
    """Build all components once for the T12 interface-parity suite."""
    return ComponentSweep.built_components(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900))


# ======================================================================================================================
# T12: Shared interface parity between SimpleDHWStorage and StratifiedDHWStorage (§4.1, §6)
# ======================================================================================================================


def _input_signature(inp: ComponentInput) -> Tuple[Any, ...]:
    """Comparable tuple of every contract property of a ``ComponentInput``."""
    loop_sig = (
        None
        if inp.fluid_loop is None
        else (
            inp.fluid_loop.loop.name,
            inp.fluid_loop.quantity,
            inp.fluid_loop.loop.carrier,
            inp.fluid_loop.loop.fluid,
            inp.fluid_loop.loop.supplies,
            inp.fluid_loop.loop.pumps,
            inp.fluid_loop.loop.may_cool,
        )
    )
    return (inp.field_name, inp.loadtype, inp.unit, inp.is_mandatory, inp.allow_unconnected_mandatory, loop_sig)


def _output_signature(out: ComponentOutput) -> Tuple[Any, ...]:
    """Comparable tuple of every contract property of a ``ComponentOutput``."""
    loop_sig = (
        None
        if out.fluid_loop is None
        else (
            out.fluid_loop.loop.name,
            out.fluid_loop.quantity,
            out.fluid_loop.loop.carrier,
            out.fluid_loop.loop.fluid,
            out.fluid_loop.loop.supplies,
            out.fluid_loop.loop.pumps,
            out.fluid_loop.loop.may_cool,
        )
    )
    return (
        out.field_name,
        out.load_type,
        out.unit,
        out.energy_port,
        loop_sig,
        out.statistic,
        out.aggregation,
        tuple(out.postprocessing_flag or ()),
        out.display_name,
    )


def test_t12_shared_interface_parity(swept: List[BuiltComponent]) -> None:
    """T12: ``StratifiedDHWStorage`` matches ``SimpleDHWStorage`` across every §4.1 contract item."""
    mixed = next(entry.component for entry in swept if entry.component_class is SimpleDHWStorage)
    stratified = next(entry.component for entry in swept if entry.component_class is StratifiedDHWStorage)
    assert isinstance(mixed, SimpleDHWStorage)
    assert isinstance(stratified, StratifiedDHWStorage)

    # 1. Inputs: exact parity in names, types, units, mandatory flags, allow_unconnected_mandatory, and loop tags.
    assert [_input_signature(i) for i in stratified.inputs] == [_input_signature(i) for i in mixed.inputs]

    # 2. Outputs: every mixed output exists with identical contract; extra outputs are only layers + NumberOfSubsteps.
    mixed_outputs = {out.field_name: _output_signature(out) for out in mixed.outputs}
    stratified_outputs = {out.field_name: _output_signature(out) for out in stratified.outputs}
    for name, sig in mixed_outputs.items():
        assert name in stratified_outputs, f"StratifiedDHWStorage is missing output {name!r}"
        assert stratified_outputs[name] == sig, f"Output {name!r} differs: {stratified_outputs[name]} != {sig}"

    extra_names = set(stratified_outputs) - set(mixed_outputs)
    assert StratifiedDHWStorage.NumberOfSubsteps in extra_names
    layer_numbers: List[int] = []
    for name in extra_names:
        if name == StratifiedDHWStorage.NumberOfSubsteps:
            continue
        match = LAYER_OUTPUT_PATTERN.match(name)
        assert match is not None, f"Unexpected extra output on StratifiedDHWStorage: {name!r}"
        layer_numbers.append(int(match.group(1)))
    assert sorted(layer_numbers) == list(range(1, stratified.layers.number_of_layers + 1))

    # Both classes expose the two lower-pocket outputs and the three smooth charge-control outputs.
    for shared_output in (
        SimpleDHWStorage.LowerSensorWaterTemperatureAtStartOfStepInCelsius,
        SimpleDHWStorage.LowerSensorWaterTemperatureAtEndOfStepInCelsius,
        SimpleDHWStorage.ChargeControlTemperatureAtStartOfStepInCelsius,
        SimpleDHWStorage.ChargeControlTemperatureAtEndOfStepInCelsius,
        SimpleDHWStorage.ChargeControlTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius,
    ):
        assert shared_output in mixed_outputs
        assert shared_output in stratified_outputs

    # 3. Fluid loops: identical declarations.
    mixed_loops = [(ps.loop.name, ps.loop.carrier, ps.loop.fluid, ps.loop.supplies, ps.loop.pumps, ps.loop.may_cool) for ps in mixed.port_sets()]
    strat_loops = [(ps.loop.name, ps.loop.carrier, ps.loop.fluid, ps.loop.supplies, ps.loop.pumps, ps.loop.may_cool) for ps in stratified.port_sets()]
    assert strat_loops == mixed_loops

    # 4. Cylinder's own default connections from its partners.
    def _conn_map(comp: Component) -> Dict[str, List[Tuple[str, str, str]]]:
        return {
            src: [(c.target_input_name, c.source_class_name, c.source_output_name) for c in conns]
            for src, conns in comp.default_connections.items()
        }

    assert _conn_map(stratified) == _conn_map(mixed)

    # 5. Every partner's default connections from SimpleDHWStorage and StratifiedDHWStorage match output for output.
    partners_seen: List[str] = []
    for entry in swept:
        conns_by_source = entry.component.default_connections
        has_mixed = "SimpleDHWStorage" in conns_by_source
        has_strat = "StratifiedDHWStorage" in conns_by_source
        assert has_mixed == has_strat, (
            f"{entry.component_class.__name__} ({entry.label}) declares default connections from "
            f"{'SimpleDHWStorage' if has_mixed else 'StratifiedDHWStorage'} only"
        )
        if has_mixed:
            partners_seen.append(entry.component_class.__name__)
            mixed_pairs = [(c.target_input_name, c.source_output_name) for c in conns_by_source["SimpleDHWStorage"]]
            strat_pairs = [(c.target_input_name, c.source_output_name) for c in conns_by_source["StratifiedDHWStorage"]]
            assert strat_pairs == mixed_pairs, f"Partner {entry.component_class.__name__} ({entry.label}) wiring mismatch"
    expected_partners = {
        "GenericBoiler",
        "GenericBoilerController",
        "MoreAdvancedHeatPumpHPLib",
        "MoreAdvancedHeatPumpHPLibControllerDHW",
        "SolarThermalSystem",
        "SolarThermalSystemController",
        "DistrictHeating",
        "DistrictHeatingController",
        "ElectricHeating",
        "ElectricHeatingController",
    }
    assert expected_partners <= set(partners_seen)

    # 6. Economics: cost_relevance declared directly on both class bodies, identical cost facts.
    assert vars(SimpleDHWStorage).get("cost_relevance") == CostRelevance.PRICED
    assert vars(StratifiedDHWStorage).get("cost_relevance") == CostRelevance.PRICED
    mixed_facts = extract_cost_facts(mixed)
    strat_facts = extract_cost_facts(stratified)
    assert strat_facts == mixed_facts
    assert strat_facts.facts is not None
    assert strat_facts.facts.asset_class == lt.ComponentType.DOMESTIC_HOT_WATER_STORAGE
    assert strat_facts.facts.size == pytest.approx(250.0)

    # 7. Configuration parity: shared fields and preset_standard.
    assert "standard" in presets_of(SimpleDHWStorageConfig)
    assert "standard" in presets_of(StratifiedDHWStorageConfig)
    mixed_fields = {f.name: f for f in dataclasses.fields(SimpleDHWStorageConfig)}
    strat_fields = {f.name: f for f in dataclasses.fields(StratifiedDHWStorageConfig)}
    for name, mf in mixed_fields.items():
        assert name in strat_fields, f"StratifiedDHWStorageConfig is missing shared field {name!r}"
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
# T7 (component driver): save/restore pass safety and running maximum n_max (§4.8, §6)
# ======================================================================================================================


def test_t7_component_save_restore_running_maximum_and_pass_closure() -> None:
    """T7 component driver: ``n_max`` survives ``i_restore_state`` and flow-free passes, resets in ``i_save_state``."""
    storage = _build_storage(seconds_per_timestep=900, volume_in_liter=250.0, number_of_layers=20)
    stsv, sources = _wire_standalone_inputs(storage)
    storage.i_prepare_simulation()

    t0_profile = tuple(20.0 + 2.0 * i for i in range(20))
    storage.state = StratifiedTankState(layer_temperatures_in_celsius=t0_profile)
    storage.i_save_state()
    assert storage.largest_number_of_substeps_in_step == 1

    # Pass 1: 1.0 kg/s at 900 s on N=20 (M_k = 12.4 kg) -> Co = 900/12.4 = 72.58 -> n = 73.
    storage.i_restore_state()
    _set_storage_inputs(stsv, sources, primary_flow_kg_per_s=1.0, primary_temp_c=65.0)
    storage.i_simulate(0, stsv, False)
    n_pass_1 = int(_output_value(stsv, storage.number_of_substeps_channel))
    assert n_pass_1 == math.ceil(1.0 * 900.0 / storage.layers.layer_mass_kg)
    assert storage.largest_number_of_substeps_in_step == n_pass_1
    assert storage.state.layer_temperatures_in_celsius != t0_profile

    # Pass 2: restore rolls back layers to t0_profile, but keeps n_max; smaller flow stays at n_pass_1.
    storage.i_restore_state()
    assert storage.state.layer_temperatures_in_celsius == t0_profile
    assert storage.largest_number_of_substeps_in_step == n_pass_1
    _set_storage_inputs(stsv, sources, primary_flow_kg_per_s=0.05, primary_temp_c=65.0, water_consumption_liter=2.0)
    storage.i_simulate(0, stsv, False)
    assert int(_output_value(stsv, storage.number_of_substeps_channel)) == n_pass_1
    # Check per-pass energy balance closes on this raised pass.
    q_in = _output_value(stsv, storage.thermal_energy_from_heat_generator_channel) + _output_value(
        stsv, storage.thermal_energy_from_secondary_heat_generator_channel
    )
    q_tap = _output_value(stsv, storage.thermal_energy_dhw_channel)
    q_loss = (
        _output_value(stsv, storage.heat_loss_channel) + _output_value(stsv, storage.heat_to_heated_zone_channel)
    ) * (900.0 / 3600.0)
    delta_u = _output_value(stsv, storage.thermal_energy_increase_in_storage_channel)
    assert q_in - q_tap - q_loss == pytest.approx(delta_u, abs=1e-9)

    # Pass 3: flow-free pass executes n = 1, closes balance, and preserves n_max.
    storage.i_restore_state()
    _set_storage_inputs(stsv, sources, primary_flow_kg_per_s=0.0, secondary_flow_kg_per_s=0.0, water_consumption_liter=0.0)
    storage.i_simulate(0, stsv, False)
    assert int(_output_value(stsv, storage.number_of_substeps_channel)) == 1
    assert storage.largest_number_of_substeps_in_step == n_pass_1
    q_loss_ff = _output_value(stsv, storage.heat_loss_channel) * (900.0 / 3600.0)
    delta_u_ff = _output_value(stsv, storage.thermal_energy_increase_in_storage_channel)
    assert -q_loss_ff == pytest.approx(delta_u_ff, abs=1e-9)

    # Pass 4: flowing pass again resumes at n_max.
    storage.i_restore_state()
    _set_storage_inputs(stsv, sources, primary_flow_kg_per_s=0.05, primary_temp_c=65.0)
    storage.i_simulate(0, stsv, False)
    assert int(_output_value(stsv, storage.number_of_substeps_channel)) == n_pass_1

    # Next step: i_save_state resets n_max to 1; a small flow uses the 60 s floor (n = 15 at 900 s).
    storage.i_save_state()
    assert storage.largest_number_of_substeps_in_step == 1
    storage.i_restore_state()
    _set_storage_inputs(stsv, sources, primary_flow_kg_per_s=0.05, primary_temp_c=65.0)
    storage.i_simulate(1, stsv, False)
    assert int(_output_value(stsv, storage.number_of_substeps_channel)) == 15


def test_mixed_dhw_storage_lower_pocket_repeats_single_node_temperatures() -> None:
    """On ``SimpleDHWStorage``, the two lower-pocket outputs repeat ``T0`` and ``T_end`` bit-for-bit."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    config = SimpleDHWStorageConfig(
        component_id=ComponentID(name="DHWStorage"),
        volume_heating_water_storage_in_liter=250.0,
        installation_location=lt.InstallationLocation.UNHEATED_SPACE,
    )
    mixed = SimpleDHWStorage(my_simulation_parameters=parameters, config=config)
    stsv, sources = _wire_standalone_inputs(mixed)
    mixed.i_prepare_simulation()
    mixed.i_save_state()
    mixed.i_restore_state()
    _set_storage_inputs(stsv, sources, primary_flow_kg_per_s=0.1, primary_temp_c=65.0, water_consumption_liter=5.0)
    mixed.i_simulate(0, stsv, False)
    assert _output_value(stsv, mixed.lower_sensor_water_temperature_at_start_of_step_channel) == _output_value(
        stsv, mixed.water_temperature_at_start_of_step_channel
    )
    assert _output_value(stsv, mixed.lower_sensor_water_temperature_at_end_of_step_channel) == _output_value(
        stsv, mixed.water_temperature_at_end_of_step_in_celsius_channel
    )


# ======================================================================================================================
# T9: Full closed-loop simulation & energy-balance report at 60 s and 900 s (§6)
# ======================================================================================================================


@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_t9_stratified_balance_closes_and_loops_pass(tmp_path: Path, seconds_per_timestep: int) -> None:
    """T9: ``StratifiedDHWStorage`` (N=10) closes every step and loop check at 60 s and 900 s."""
    setup_file = ROOT / "energy_systems" / "household_gas_solar_thermal.energy_system.yaml"
    results, built = _run_solar_setup(
        tmp_path,
        setup_file,
        start="2021-06-01",
        end="2021-06-02",
        seconds_per_timestep=seconds_per_timestep,
        class_overrides={"DHWStorage": STRATIFIED_CLASS_PATH},
    )
    report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    assert report["verdict"] == "closes"
    assert not report["loop_faults"]
    assert not report["undeclared"]

    entries = {entry["component"]: entry for entry in report["components"]}
    dhw_entry = entries["DHWStorage"]
    assert dhw_entry["verdict"] == "closes"
    assert dhw_entry["failing_steps"] == 0
    assert dhw_entry["worst_step"] is None
    assert abs(dhw_entry["residual_kwh"]) <= 1e-6 * max(1.0, dhw_entry["throughput_kwh"])
    assert dhw_entry["production_kwh"] > 0.5

    links = {(link["sender"], link["receiver"], link["carrier"]): link for link in report["links"]}
    for generator in ("CondensingGasBoiler", "SolarThermalSystem"):
        link = links[(generator, "DHWStorage", "domestic_hot_water_heat")]
        assert link["verdict"] == "closes"
        assert link["sent_kwh"] == link["received_kwh"]

    # Pocket outputs match linearly interpolated layer centres (at N=10: lower 0.14 = 0.1*L1 + 0.9*L2, upper 0.70 = 0.5*(L7+L8)).
    frame: pd.DataFrame = built.simulator.results_data_frame
    layer1 = _column(frame, "DHWStorage", StratifiedDHWStorage.layer_temperature_output_name(1))
    layer2 = _column(frame, "DHWStorage", StratifiedDHWStorage.layer_temperature_output_name(2))
    layer7 = _column(frame, "DHWStorage", StratifiedDHWStorage.layer_temperature_output_name(7))
    layer8 = _column(frame, "DHWStorage", StratifiedDHWStorage.layer_temperature_output_name(8))
    lower_t0 = _column(frame, "DHWStorage", StratifiedDHWStorage.LowerSensorWaterTemperatureAtStartOfStepInCelsius)
    upper_t0 = _column(frame, "DHWStorage", StratifiedDHWStorage.WaterTemperatureAtStartOfStepInCelsius)
    assert ((lower_t0 - (0.1 * layer1 + 0.9 * layer2)).abs() <= 1e-12).all()
    assert ((upper_t0 - 0.5 * (layer7 + layer8)).abs() <= 1e-12).all()


# ======================================================================================================================
# T13: Build-time refusals, preset/sizing/economics checks, temperature bounds & coarse 900 s twin run (§4.7, §6)
# ======================================================================================================================


def test_t13_build_time_refusals_and_preset_sizing() -> None:
    """T13: build-time refusals (D6, §4.7), ``preset_standard`` defaults, sizing law and temperature check."""
    # Preset defaults (D8, sourced in bead hisim-stratified-cylinder-defaults-1eff).
    preset = StratifiedDHWStorageConfig.preset_standard("DHWStorage")
    assert preset.number_of_layers == 10
    assert preset.primary_coil_inlet_height_as_fraction_of_height == 0.82
    assert preset.primary_coil_outlet_height_as_fraction_of_height == 0.60
    assert preset.secondary_coil_inlet_height_as_fraction_of_height == 0.32
    assert preset.secondary_coil_outlet_height_as_fraction_of_height == 0.10
    assert preset.upper_sensor_height_as_fraction_of_height == 0.70
    assert preset.lower_sensor_height_as_fraction_of_height == 0.14
    assert preset.effective_vertical_conductivity_in_watt_per_meter_kelvin == 1.5

    # Sizing law matches SimpleDHWStorageConfig (250 l/apartment, at least 1 apartment).
    for apartments, expected_liters in ((0, 250.0), (1, 250.0), (3, 750.0)):
        resolved = StratifiedDHWStorageConfig.preset_standard("DHWStorage").resolve(
            SizingContext(number_of_apartments=apartments, technical_room_location=lt.InstallationLocation.UNHEATED_SPACE)
        )
        assert concrete(resolved.volume_heating_water_storage_in_liter) == expected_liters
        assert concrete(resolved.installation_location) == lt.InstallationLocation.UNHEATED_SPACE

    # Build-time refusals.
    for bad_n in (0, 1, -3, True, 3.5):
        with pytest.raises(InvalidNumberOfLayersError):
            _build_storage(number_of_layers=bad_n)  # type: ignore[arg-type]

    bad_height_cases: Tuple[Dict[str, Any], ...] = (
        {"primary_coil_inlet_height_as_fraction_of_height": 1.1},
        {"secondary_coil_outlet_height_as_fraction_of_height": -0.05},
        {"upper_sensor_height_as_fraction_of_height": 1.2},
        {"lower_sensor_height_as_fraction_of_height": -0.1},
    )
    for bad_height_kwargs in bad_height_cases:
        with pytest.raises(PortHeightOutOfRangeError):
            _build_storage(**bad_height_kwargs)

    with pytest.raises(InvertedCoilPortsError):
        _build_storage(
            primary_coil_inlet_height_as_fraction_of_height=0.4,
            primary_coil_outlet_height_as_fraction_of_height=0.8,
        )

    with pytest.raises(ConductionStabilityError):
        _build_storage(seconds_per_timestep=3600, number_of_layers=40)

    # N=20 at 3600 s is stable and accepted (D6).
    accepted = _build_storage(seconds_per_timestep=3600, number_of_layers=20)
    assert accepted.layers.number_of_layers == 20

    # Non-positive volume refused.
    with pytest.raises(hydronics.NonPositiveHeatCapacityError):
        _build_storage(volume_in_liter=0.0)

    # Half-wired secondary coil refused in i_prepare_simulation.
    half_wired = _build_storage()
    half_wired.water_temperature_secondary_heat_generator_input_channel.src_object_name = "SolarThermalSystem"
    half_wired.water_temperature_secondary_heat_generator_input_channel.src_field_name = "WaterTemperatureOutput"
    with pytest.raises(CoilWiredByHalfError):
        half_wired.i_prepare_simulation()

    # Temperature check (i_doublecheck) covers both coldest and hottest layers (§4.6).
    checked = _build_storage(number_of_layers=4)
    stsv, _ = _wire_standalone_inputs(checked)
    checked.state = StratifiedTankState(layer_temperatures_in_celsius=(-0.5, 40.0, 50.0, 60.0))
    with pytest.raises(ValueError, match="way too high or too low"):
        checked.i_doublecheck(0, stsv)
    checked.state = StratifiedTankState(layer_temperatures_in_celsius=(20.0, 40.0, 60.0, 91.0))
    with pytest.raises(ValueError, match="way too high or too low"):
        checked.i_doublecheck(0, stsv)


def test_t13_coarse_900s_heatpump_solar_twin_run(tmp_path: Path) -> None:
    """T13: one January week at 900 s of the heat-pump solar twin with ``StratifiedDHWStorage`` closes and obeys D1."""
    setup_file = ROOT / "energy_systems" / "household_heatpump_solar_thermal_building_sizer.composed.energy_system.yaml"
    results, built = _run_solar_setup(
        tmp_path,
        setup_file,
        start="2021-01-10",
        end="2021-01-17",
        seconds_per_timestep=900,
        class_overrides={"dhw-DHWStorage": STRATIFIED_CLASS_PATH},
    )
    report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    assert report["verdict"] == "closes"
    assert not report["loop_faults"]
    dhw_entry = next(entry for entry in report["components"] if entry["component"] == "dhw-DHWStorage")
    assert dhw_entry["verdict"] == "closes" and dhw_entry["failing_steps"] == 0

    frame: pd.DataFrame = built.simulator.results_data_frame
    substeps = _column(frame, "dhw-DHWStorage", StratifiedDHWStorage.NumberOfSubsteps)
    primary_flow = _column(frame, "dhw-DHWStorage", StratifiedDHWStorage.WaterMassFlowRateToHeatGenerator)
    secondary_flow = _column(frame, "dhw-DHWStorage", StratifiedDHWStorage.WaterMassFlowRateToSecondaryHeatGenerator)
    tap_demand = _column(frame, "dhw-DHWStorage", StratifiedDHWStorage.WaterMassFlowRateOfDHW)

    flow_free = (primary_flow == 0.0) & (secondary_flow == 0.0) & (tap_demand == 0.0)
    flowing = ~flow_free
    assert flow_free.any() and flowing.any()
    assert (substeps[flow_free] == 1.0).all()
    assert (substeps[flowing] >= 15.0).all()


# ======================================================================================================================
# T11: Sensor pocket wiring (backups -> upper pocket, solar -> lower pocket), assembly need, bit-identical mixed run
# ======================================================================================================================


def test_t11_default_sensor_pocket_wiring_and_solar_assembly(swept: List[BuiltComponent]) -> None:
    """T11: backups read the upper pocket, solar controller & collector read the lower pocket on both DHW classes."""
    by_class: Dict[str, List[Component]] = {}
    for entry in swept:
        by_class.setdefault(entry.component_class.__name__, []).append(entry.component)

    # 1. Backup controllers keep on/off hysteresis on the upper pocket (WaterTemperatureAtStartOfStepInCelsius) and
    #    wire their part-load rule to the smooth charge-control outputs on both cylinder classes (D13).
    backup_controllers = (
        (
            "GenericBoilerController",
            "WaterTemperatureInputFromDHWStorage",
            "WaterTemperatureAtEndOfStepFromDHWStorageInCelsius",
            "WaterTemperatureAtEndOfStepWithoutBoilerFromDHWStorageInCelsius",
        ),
        (
            "MoreAdvancedHeatPumpHPLibControllerDHW",
            "WaterTemperatureInputFromDHWStorage",
            "WaterTemperatureAtEndOfStepFromDHWStorageInCelsius",
            "WaterTemperatureAtEndOfStepWithoutHeatPumpFromDHWStorageInCelsius",
        ),
        ("DistrictHeatingController", "WaterTemperatureInputFromWarmWaterStorage", None, None),
        ("ElectricHeatingController", "WaterTemperatureInputFromWarmWaterStorage", None, None),
    )
    for controller_name, start_input, end_input, without_input in backup_controllers:
        candidates = [c for c in by_class[controller_name] if "SimpleDHWStorage" in c.default_connections]
        assert candidates, f"No {controller_name} variant with DHW connections found"
        for controller in candidates:
            for storage_name in ("SimpleDHWStorage", "StratifiedDHWStorage"):
                mapping = {c.target_input_name: c.source_output_name for c in controller.default_connections[storage_name]}
                assert mapping[start_input] == StratifiedDHWStorage.WaterTemperatureAtStartOfStepInCelsius
                if end_input is not None:
                    assert mapping[end_input] == StratifiedDHWStorage.ChargeControlTemperatureAtEndOfStepInCelsius
                if without_input is not None:
                    assert mapping[without_input] == (
                        StratifiedDHWStorage.ChargeControlTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius
                    )

    # Heat pump's coarse-step DHW trajectory COP reads the smooth charge-control start/end temperatures on both classes.
    hp_with_dhw = [c for c in by_class["MoreAdvancedHeatPumpHPLib"] if "SimpleDHWStorage" in c.default_connections]
    assert hp_with_dhw
    for hp in hp_with_dhw:
        for storage_name in ("SimpleDHWStorage", "StratifiedDHWStorage"):
            hp_map = {c.target_input_name: c.source_output_name for c in hp.default_connections[storage_name]}
            assert hp_map["DHWStorageTemperatureAtStartOfStepInCelsius"] == (
                StratifiedDHWStorage.ChargeControlTemperatureAtStartOfStepInCelsius
            )
            assert hp_map["DHWStorageTemperatureAtEndOfStepInCelsius"] == (
                StratifiedDHWStorage.ChargeControlTemperatureAtEndOfStepInCelsius
            )

    # 2. Solar controller & collector wire to the lower pocket on both DHW classes.
    collector = by_class["SolarThermalSystem"][0]
    solar_controller = by_class["SolarThermalSystemController"][0]
    for storage_name in ("SimpleDHWStorage", "StratifiedDHWStorage"):
        coll_map = {c.target_input_name: c.source_output_name for c in collector.default_connections[storage_name]}
        assert coll_map[SolarThermalSystem.TemperatureCollectorInletAtStartOfStepInCelsius] == (
            StratifiedDHWStorage.LowerSensorWaterTemperatureAtStartOfStepInCelsius
        )
        assert coll_map[SolarThermalSystem.TemperatureCollectorInletDegC] == (
            StratifiedDHWStorage.StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius
        )
        ctrl_map = {c.target_input_name: c.source_output_name for c in solar_controller.default_connections[storage_name]}
        assert ctrl_map[SolarThermalSystemController.StorageTemperatureAtStartOfStepInCelsius] == (
            StratifiedDHWStorage.LowerSensorWaterTemperatureAtStartOfStepInCelsius
        )
        assert ctrl_map[SolarThermalSystemController.StorageTemperatureAtEndOfStepInCelsius] == (
            StratifiedDHWStorage.LowerSensorWaterTemperatureAtEndOfStepInCelsius
        )
        assert ctrl_map[SolarThermalSystemController.StorageTemperatureAtEndOfStepWithoutCollectorInCelsius] == (
            StratifiedDHWStorage.WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius
        )

    # 3. Solar thermal assembly's cylinder_temperature need binds to the lower-pocket outputs for both classes.
    resolver = AssemblyResolver([ROOT / "energy_systems" / "assemblies"])
    solar_assembly = resolver.resolve("heating/solar_thermal", "test").model
    cyl_need = solar_assembly.ports["cylinder_temperature"]
    assert set(cyl_need.partner) == {"SimpleDHWStorage", "StratifiedDHWStorage"}
    assert cyl_need.wires == {
        SolarThermalSystemController.StorageTemperatureAtStartOfStepInCelsius: (
            StratifiedDHWStorage.LowerSensorWaterTemperatureAtStartOfStepInCelsius
        ),
        SolarThermalSystemController.StorageTemperatureAtEndOfStepInCelsius: (
            StratifiedDHWStorage.LowerSensorWaterTemperatureAtEndOfStepInCelsius
        ),
        SolarThermalSystemController.StorageTemperatureAtEndOfStepWithoutCollectorInCelsius: (
            StratifiedDHWStorage.WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius
        ),
    }


def test_t11_solar_warms_cold_lower_half_while_upper_half_is_hot() -> None:
    """T11: default lower-pocket wiring runs the solar collector when the lower half is cold and upper half is > 80 °C."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    storage = _build_storage(seconds_per_timestep=900, volume_in_liter=250.0, number_of_layers=10)
    collector = SolarThermalSystem(
        my_simulation_parameters=parameters,
        config=SolarThermalSystemConfig.preset_flat_plate("SolarThermalSystem").resolve(
            SizingContext(number_of_apartments=1)
        ),
    )
    controller = SolarThermalSystemController(
        my_simulation_parameters=parameters,
        config=SolarThermalSystemControllerConfig.preset_standard("SolarThermalSystemController"),
    )

    # Wire collector <-> controller <-> stratified cylinder strictly through default connections,
    # then bind source_output references just as Simulator.connect_all_components does.
    collector.connect_only_predefined_connections(storage)
    collector.connect_only_predefined_connections(controller)
    controller.connect_only_predefined_connections(storage)
    controller.connect_only_predefined_connections(collector)
    storage.connect_only_predefined_connections(collector)

    all_components: Tuple[Component, ...] = (storage, collector, controller)
    outputs_by_key: Dict[Tuple[str, str], ComponentOutput] = {
        (component.component_name, out.field_name): out
        for component in all_components
        for out in component.outputs
    }
    for component in all_components:
        for inp in component.inputs:
            if inp.src_object_name is not None and inp.src_field_name is not None:
                inp.source_output = outputs_by_key[(inp.src_object_name, inp.src_field_name)]

    # Attach fake weather / ambient / zero-backup / zero-demand inputs for remaining unconnected channels.
    fakes: Dict[str, ComponentOutput] = {}
    for component in (collector, storage):
        for inp in component.inputs:
            if inp.source_output is not None:
                continue
            key = f"{component.component_name}.{inp.field_name}"
            fake = ComponentOutput(
                f"Fake_{len(fakes)}",
                inp.field_name,
                inp.loadtype,
                inp.unit,
                component_id=ComponentID(f"Fake_{len(fakes)}"),
            )
            inp.source_output = fake
            inp.src_object_name = fake.component_name
            inp.src_field_name = fake.field_name
            fakes[key] = fake

    items: List[Any] = [*fakes.values(), storage, collector, controller]
    stsv = SingleTimeStepValues(fft.get_number_of_outputs(items))
    fft.add_global_index_of_components(items)

    # Sunny midday weather and 20 °C cellar surroundings; backup and tap idle.
    fake_values = {
        "SolarThermalSystem.TemperatureOutsideDegC": 25.0,
        "SolarThermalSystem.GlobalHorizontalIrradianceWM2": 850.0,
        "SolarThermalSystem.DiffuseHorizontalIrradianceWM2": 120.0,
        "SolarThermalSystem.Azimuth": 180.0,
        "SolarThermalSystem.ApparentZenith": 30.0,
        "DHWStorage.IndoorAirTemperatureInCelsius": 20.0,
        "DHWStorage.UnheatedCellarTemperatureInCelsius": 20.0,
        "DHWStorage.OutsideAirTemperatureInCelsius": 25.0,
        "DHWStorage.WaterConsumption": 0.0,
        "DHWStorage.WaterTemperatureFromHeatGenerator": 60.0,
        "DHWStorage.WaterMassFlowRateFromHeatGenerator": 0.0,
    }
    for key, val in fake_values.items():
        stsv.set_output_value(fakes[key], val)

    # Stratified profile: lower 5 layers cold (20 °C), upper 5 layers hot (82 °C, above 80 °C full-storage stop!).
    cold_bottom_hot_top = (20.0, 20.0, 20.0, 20.0, 20.0, 82.0, 82.0, 82.0, 82.0, 82.0)
    storage.state = StratifiedTankState(layer_temperatures_in_celsius=cold_bottom_hot_top)
    for component in all_components:
        component.i_prepare_simulation()

    # Step 0 warms the standing collector in the sun; step 1 starts with a hot collector sensor (> 27 °C) while
    # the lower pocket is ~20 °C and the upper pocket is > 80 °C, so the solar pump switches on and heats layer 1.
    for timestep in (0, 1):
        for component in all_components:
            component.i_save_state()
        for _ in range(15):
            for component in all_components:
                component.i_restore_state()
            storage.i_simulate(timestep, stsv, False)
            collector.i_simulate(timestep, stsv, False)
            controller.i_simulate(timestep, stsv, False)

    # Controller reads lower pocket (~20 °C, not >80 °C upper pocket) -> pump runs and heats the bottom layer!
    lower_t0_step1 = stsv.get_input_value(controller.storage_temperature_at_start_deg_c_input_channel)
    assert lower_t0_step1 < 25.0
    assert stsv.get_input_value(collector.inlet_temperature_at_start_of_step_input_channel) == pytest.approx(
        lower_t0_step1
    )
    assert _output_value(stsv, storage.water_temperature_at_start_of_step_channel) > 80.0
    assert _output_value(stsv, controller.control_signal_to_solar_thermal_system_channel) == 1.0
    assert _output_value(stsv, collector.thermal_power_w_output_channel) > 500.0
    assert storage.state.layer_temperatures_in_celsius[0] > lower_t0_step1


def test_t11_mixed_cylinder_solar_run_is_bit_identical_between_pockets(tmp_path: Path) -> None:
    """T11: on ``SimpleDHWStorage``, lower-pocket wiring produces bit-identical results to upper-pocket wiring."""
    setup_file = ROOT / "energy_systems" / "household_gas_solar_thermal.energy_system.yaml"
    base_text = setup_file.read_text(encoding="utf-8").replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE")

    mixed_overrides = {"DHWStorage": SimpleDHWStorage.get_full_classname()}

    # Run A: default (lower-pocket) wiring on SimpleDHWStorage.
    results_lower, built_lower = _run_solar_setup(
        tmp_path / "lower",
        setup_file,
        start="2021-06-01",
        end="2021-06-03",
        seconds_per_timestep=900,
        class_overrides=mixed_overrides,
    )
    del results_lower

    # Run B: explicit upper-pocket wires on SolarThermalSystem and SolarThermalSystemController (pre-PR-4 wiring).
    upper_text = base_text.replace(
        "  SolarThermalSystem:\n"
        "    class: hisim.components.solar_thermal_system.SolarThermalSystem\n"
        "    preset: flat_plate\n"
        "    inputs:\n"
        "      - Weather\n"
        "      - SolarThermalSystemController\n"
        "      - DHWStorage",
        "  SolarThermalSystem:\n"
        "    class: hisim.components.solar_thermal_system.SolarThermalSystem\n"
        "    preset: flat_plate\n"
        "    inputs:\n"
        "      - Weather\n"
        "      - SolarThermalSystemController\n"
        "      - input: TemperatureCollectorInletDegC\n"
        "        from: DHWStorage.StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius\n"
        "      - input: TemperatureCollectorInletAtStartOfStepInCelsius\n"
        "        from: DHWStorage.WaterTemperatureAtStartOfStepInCelsius\n"
        "      - input: WaterMassFlowInput\n"
        "        from: DHWStorage.WaterMassFlowRateToSecondaryHeatGenerator",
    ).replace(
        "  SolarThermalSystemController:\n"
        "    class: hisim.components.solar_thermal_system.SolarThermalSystemController\n"
        "    preset: standard\n"
        "    inputs:\n"
        "      - SolarThermalSystem\n"
        "      - DHWStorage",
        "  SolarThermalSystemController:\n"
        "    class: hisim.components.solar_thermal_system.SolarThermalSystemController\n"
        "    preset: standard\n"
        "    inputs:\n"
        "      - SolarThermalSystem\n"
        "      - input: StorageTemperatureAtStartOfStepInCelsius\n"
        "        from: DHWStorage.WaterTemperatureAtStartOfStepInCelsius\n"
        "      - input: StorageTemperatureAtEndOfStepInCelsius\n"
        "        from: DHWStorage.WaterTemperatureAtEndOfStepInCelsius\n"
        "      - input: StorageTemperatureAtEndOfStepWithoutCollectorInCelsius\n"
        "        from: DHWStorage.WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius",
    )
    assert upper_text != base_text, "Expected solar wiring blocks to be replaced in household_gas_solar_thermal"
    upper_dir = tmp_path / "upper"
    upper_dir.mkdir(parents=True, exist_ok=True)
    upper_es = upper_dir / "system.energy_system.yaml"
    upper_es.write_text(upper_text, encoding="utf-8")
    upper_params = upper_dir / "period.simulation.yaml"
    upper_params.write_text(
        "start_date: '2021-06-01T00:00:00'\n"
        "end_date: '2021-06-03T00:00:00'\n"
        "seconds_per_timestep: 900\n"
        "country: DE\n"
        "logging_level: 3\n"
        "post_processing_options: [EXPORT_ENERGY_BALANCE]\n",
        encoding="utf-8",
    )
    built_upper = ClassOverrideExecutor.run_file(upper_es, upper_params, upper_dir / "results", mixed_overrides)

    frame_lower: pd.DataFrame = built_lower.simulator.results_data_frame
    frame_upper: pd.DataFrame = built_upper.simulator.results_data_frame
    # Ensure the solar collector actually ran (non-vacuous test).
    solar_energy_wh = _column(frame_lower, "SolarThermalSystem", SolarThermalSystem.ThermalEnergyOutput).sum()
    assert solar_energy_wh > 1000.0, f"Expected active solar collection, got {solar_energy_wh} Wh"
    assert list(frame_lower.columns) == list(frame_upper.columns)
    for col in frame_lower.columns:
        assert (frame_lower[col] == frame_upper[col]).all(), f"Column {col!r} differed on SimpleDHWStorage"

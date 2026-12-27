"""Seam and contract tests for frozen ``EconomicsInput`` (hisim-seam-economics-input-5d07).

Verifies:
1. Importing ``hisim.postprocessing.postprocessing_main`` in a clean subprocess loads no ``hisim.economics`` module.
2. Importing ``hisim.setup_rules.components`` in a clean subprocess loads no ``hisim.economics`` module.
3. ``EconomicsInput`` frozen by ``Simulator.freeze_economics_input`` holds no live ``Component``,
   ``ComponentWrapper``, or ``ConfigBase`` instances.
4. ``ADAPTER_PRICED_CLASS_NAMES`` in ``hisim.contracts.cost_facts`` matches ``FactsExtractors.BY_CLASS_NAME``.
5. End-to-end simulation with lifecycle costs and KPIs writes ``economic_inputs.json``, ``lifecycle_costs.json``,
   and ``all_kpis.json``, with the frozen ``EconomicsInput`` path producing byte-identical ``economic_inputs.json``
   to legacy live-wrapper extraction.
6. ``lifecycle_costs_required=True`` raises ``LifecycleCostEngineError`` on non-``CostDataError`` failure,
   ``CostDataError`` propagates regardless, and ``lifecycle_costs_required=False`` logs and continues.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Set
from unittest import mock

import pandas as pd
import pytest

from hisim import loadtypes as lt
from hisim.component import Component, ComponentOutput, DataSourceComponent, SingleTimeStepValues
from hisim.component_wrapper import ComponentWrapper
from hisim.components.random_numbers import RandomNumbers, RandomNumbersConfig
from hisim.components.sumbuilder import SumBuilderConfig, SumBuilderForTwoInputs
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.contracts.cost_errors import CostDataError, LifecycleCostEngineError
from hisim.contracts.cost_facts import ADAPTER_PRICED_CLASS_NAMES, ComponentCostFacts, CostRelevance
from hisim.contracts.economics_input import EconomicsInput
from hisim.contracts.energy_ports import MeteredExchange
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.contracts.port_energies import PortEnergies
from hisim.contracts.run_record import RunParameters
from hisim.contracts.setup_kind import SetupKind
from hisim.economics import bridge, serialization
from hisim.economics.adapter import FactsExtractors
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator

pytestmark = pytest.mark.base

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _loaded_modules_after_import(module_name: str) -> list[str]:
    """Import ``module_name`` in a clean Python subprocess and return ``sorted(sys.modules)``."""
    script = (
        f"import importlib, json, sys\n"
        f"importlib.import_module({module_name!r})\n"
        f"print(json.dumps(sorted(sys.modules)))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    return [str(name) for name in json.loads(result.stdout)]


def _assert_no_live_objects(value: Any, *, path: str = "EconomicsInput", visited: Set[int] | None = None) -> None:
    """Recursively assert ``value`` contains no live ``Component``, ``ComponentWrapper``, or ``ConfigBase``."""
    if visited is None:
        visited = set()
    obj_id = id(value)
    if obj_id in visited:
        return
    visited.add(obj_id)

    assert not isinstance(value, (Component, ComponentWrapper, ConfigBase)), (
        f"Live object {type(value).__name__} leaked into frozen EconomicsInput at {path}"
    )
    if isinstance(value, (str, bytes, int, float, bool, type(None), pd.DataFrame, pd.Series)):
        return
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        for field in dataclasses.fields(value):
            _assert_no_live_objects(getattr(value, field.name), path=f"{path}.{field.name}", visited=visited)
    elif isinstance(value, dict):
        for k, v in value.items():
            _assert_no_live_objects(k, path=f"{path}[key={k!r}]", visited=visited)
            _assert_no_live_objects(v, path=f"{path}[{k!r}]", visited=visited)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for idx, item in enumerate(value):
            _assert_no_live_objects(item, path=f"{path}[{idx}]", visited=visited)


def test_importing_postprocessing_main_loads_no_economics_module() -> None:
    """Importing ``hisim.postprocessing.postprocessing_main`` in a fresh process loads no ``hisim.economics`` module."""
    loaded = _loaded_modules_after_import("hisim.postprocessing.postprocessing_main")
    offending = [mod for mod in loaded if mod == "hisim.economics" or mod.startswith("hisim.economics.")]
    assert not offending, f"Importing postprocessing_main loaded hisim.economics modules: {offending}"


def test_importing_setup_rules_components_loads_no_economics_module() -> None:
    """Importing ``hisim.setup_rules.components`` in a fresh process loads no ``hisim.economics`` module."""
    loaded = _loaded_modules_after_import("hisim.setup_rules.components")
    offending = [mod for mod in loaded if mod == "hisim.economics" or mod.startswith("hisim.economics.")]
    assert not offending, f"Importing setup_rules.components loaded hisim.economics modules: {offending}"


def test_adapter_priced_class_names_equals_facts_extractors_keys() -> None:
    """The contract set ``ADAPTER_PRICED_CLASS_NAMES`` stays in lockstep with ``FactsExtractors.BY_CLASS_NAME``."""
    assert ADAPTER_PRICED_CLASS_NAMES == frozenset(FactsExtractors.BY_CLASS_NAME.keys())


@dataclasses.dataclass
class _PricedProbeConfig(ConfigBase):
    """Minimal configuration for a synthetic priced component in end-to-end seam tests."""

    MAIN_CLASS = f"{__name__}._PricedProbeComponent"

    component_id: ComponentID
    rated_power_in_kw: float = 5.0


class _PricedProbeComponent(DataSourceComponent):
    """Minimal PRICED component that declares its own cost facts and zero KPI entries."""

    cost_relevance = CostRelevance.PRICED
    MODELS_NO_DEVICE = True
    SignalOutput: str = "SignalOutput"

    def __init__(self, my_simulation_parameters: SimulationParameters, config: _PricedProbeConfig) -> None:
        """Initialize the probe component with one output channel."""
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=DisplayConfig(),
        )
        self.config = config
        self.signal_c: ComponentOutput = self.add_output(
            self.component_name,
            self.SignalOutput,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Probe signal output",
        )

    def get_cost_facts(self) -> ComponentCostFacts:
        """Return deterministic PV cost facts so the lifecycle cost engine prices this device."""
        return ComponentCostFacts(
            asset_class=lt.ComponentType.PV,
            size=self.config.rated_power_in_kw,
            size_unit=lt.Units.KILOWATT,
            kpi_tag=KpiTagEnumClass.ROOFTOP_PV,
        )

    def i_save_state(self) -> None:
        """No state to save."""

    def i_restore_state(self) -> None:
        """No state to restore."""

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """No double-check required."""

    def i_prepare_simulation(self) -> None:
        """No preparation required."""

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Emit a constant signal."""
        stsv.set_output_value(self.signal_c, 1.0)


@dataclasses.dataclass
class _UnitWithPoints:
    """A stand-in for a configuration whose size follows from a list, as an air conditioner's does."""

    capacities_in_watt: list[float]
    kind: lt.AirConditionerType = lt.AirConditionerType.SPLIT
    _hidden: int = 1

    @property
    def size_in_watt(self) -> float:
        """The size the unit is sold by."""
        return max(self.capacities_in_watt)

    @property
    def points(self) -> list[float]:
        """No plain value, so it is left out."""
        return self.capacities_in_watt


@pytest.mark.base
def test_a_frozen_configuration_keeps_plain_fields_and_plain_properties() -> None:
    """Catches a size that a configuration works out from a list and that the cost engine then cannot read."""
    frozen = ComponentWrapper._freeze_config_scalars(_UnitWithPoints([3500.0, 2800.0]))  # pylint: disable=protected-access

    assert frozen == (("kind", lt.AirConditionerType.SPLIT), ("size_in_watt", 3500.0))
    assert not ComponentWrapper._freeze_config_scalars(None)  # pylint: disable=protected-access


def test_frozen_economics_input_holds_no_live_objects_and_matches_legacy_extract(tmp_path: Path) -> None:
    """Frozen ``EconomicsInput`` contains zero live objects and yields byte-identical ``economic_inputs.json``."""
    params = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=3600)
    params.result_directory = str(tmp_path / "run_out")
    params.post_processing_options = [
        PostProcessingOptions.COMPUTE_LIFECYCLE_COSTS,
        PostProcessingOptions.COMPUTE_KPIS,
        PostProcessingOptions.WRITE_KPIS_TO_JSON,
    ]
    simulator = Simulator(
        module_directory=str(tmp_path),
        module_filename="test_economics_input_e2e",
        my_simulation_parameters=params,
    )
    simulator.declare_setup_kind(SetupKind.DEMO)

    source = RandomNumbers(
        my_simulation_parameters=params,
        config=RandomNumbersConfig(
            component_id=ComponentID(name="RandomA"),
            minimum=1.0,
            maximum=2.0,
            seed=1,
        ),
    )
    sum_builder = SumBuilderForTwoInputs(
        my_simulation_parameters=params,
        config=SumBuilderConfig.preset_standard("SumAB"),
    )
    priced = _PricedProbeComponent(
        my_simulation_parameters=params,
        config=_PricedProbeConfig(component_id=ComponentID(name="ProbePV"), rated_power_in_kw=6.0),
    )
    sum_builder.connect_input(sum_builder.SumInput1, source.component_name, source.RandomOutput)
    sum_builder.connect_input(sum_builder.SumInput2, priced.component_name, priced.SignalOutput)
    simulator.add_component(source)
    simulator.add_component(priced)
    simulator.add_component(sum_builder)

    captured_inputs: list[EconomicsInput] = []
    legacy_extract_json: list[str] = []
    real_compute = bridge.compute_lifecycle_costs

    def _spy_compute(economics_input: EconomicsInput) -> None:
        captured_inputs.append(economics_input)
        _assert_no_live_objects(economics_input)
        legacy_eval = bridge.build_evaluation_inputs(
            simulator.wrapped_components,
            simulator.all_outputs,
            economics_input.results,
            params,
            port_energies=economics_input.port_energies,
        )
        legacy_extract_json.append(json.dumps(serialization.inputs_to_json(legacy_eval), sort_keys=True))
        real_compute(economics_input)

    with mock.patch("hisim.economics.bridge.compute_lifecycle_costs", side_effect=_spy_compute):
        simulator.run_all_timesteps()

    assert len(captured_inputs) == 1
    result_dir = Path(params.result_directory)
    for filename in ("economic_inputs.json", "lifecycle_costs.json", "all_kpis.json"):
        assert (result_dir / filename).is_file(), f"Missing expected output {filename}"

    frozen_eval = bridge.build_evaluation_inputs(captured_inputs[0])
    frozen_extract_json = json.dumps(serialization.inputs_to_json(frozen_eval), sort_keys=True)
    assert frozen_extract_json == legacy_extract_json[0]
    for record in captured_inputs[0].components:
        assert isinstance(record.metered_exchanges, tuple)
        assert all(isinstance(exchange, MeteredExchange) for exchange in record.metered_exchanges)

    lifecycle = json.loads((result_dir / "lifecycle_costs.json").read_text(encoding="utf-8"))
    assert "greenfield_gross" in lifecycle
    assert "ProbePV" in lifecycle["greenfield_gross"]["npv_by_component"]
    kpis = json.loads((result_dir / "all_kpis.json").read_text(encoding="utf-8"))
    assert isinstance(kpis, dict)


def test_lifecycle_costs_failure_policy_for_required_and_optional_runs() -> None:
    """``lifecycle_costs_required=True`` wraps non-``CostDataError`` errors as ``LifecycleCostEngineError``."""
    params_required = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=3600)
    params_required.require_lifecycle_costs()
    required_input = EconomicsInput(
        results=pd.DataFrame(),
        outputs=(),
        components=(),
        run_parameters=RunParameters.from_simulation_parameters(params_required),
        port_energies=PortEnergies(),
    )
    with mock.patch("hisim.economics.bridge.compute_lifecycle_costs", side_effect=RuntimeError("engine exploded")):
        with pytest.raises(LifecycleCostEngineError, match="RuntimeError: engine exploded"):
            Simulator.compute_lifecycle_costs(required_input)

    with mock.patch("hisim.economics.bridge.compute_lifecycle_costs", side_effect=CostDataError("bad catalog")):
        with pytest.raises(CostDataError, match="bad catalog"):
            Simulator.compute_lifecycle_costs(required_input)

    params_optional = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=3600)
    optional_input = EconomicsInput(
        results=pd.DataFrame(),
        outputs=(),
        components=(),
        run_parameters=RunParameters.from_simulation_parameters(params_optional),
        port_energies=PortEnergies(),
    )
    with mock.patch("hisim.economics.bridge.compute_lifecycle_costs", side_effect=RuntimeError("engine exploded")):
        Simulator.compute_lifecycle_costs(optional_input)

    with mock.patch("hisim.economics.bridge.compute_lifecycle_costs", side_effect=CostDataError("bad catalog")):
        with pytest.raises(CostDataError, match="bad catalog"):
            Simulator.compute_lifecycle_costs(optional_input)


def test_component_wrapper_freezes_metered_exchanges_and_bills_identically() -> None:
    """`ComponentWrapper.economics_record` freezes `metered_exchanges()` so frozen billing matches live billing."""
    from hisim.components.electricity_meter import ElectricityMeter, ElectricityMeterConfig
    from hisim.components.gas_meter import GasMeter, GasMeterConfig
    from hisim.contracts.carriers import EnergyCarrier

    params = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=900)
    elec_meter = ElectricityMeter(
        my_simulation_parameters=params,
        config=ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )
    gas_config = GasMeterConfig.preset_standard("GasMeter")
    gas_config.gas_loadtype = lt.LoadTypes.GAS
    gas_config.gas_supply = lt.GasSupply.LPG_TANK
    gas_meter = GasMeter(my_simulation_parameters=params, config=gas_config)

    wrappers = [
        ComponentWrapper(elec_meter, is_cachable=False, connect_automatically=False),
        ComponentWrapper(gas_meter, is_cachable=False, connect_automatically=False),
    ]
    outputs = [
        elec_meter.electricity_from_grid_in_watt_channel,
        elec_meter.electricity_to_grid_in_watt_channel,
        gas_meter.gas_from_grid_channel,
        gas_meter.gas_to_grid_channel,
    ]
    frame = pd.DataFrame(
        {
            0: [4000.0, 8000.0, 4000.0, 4000.0],  # 5 kWh bought, 8 kW peak
            1: [2000.0, 0.0, 2000.0, 0.0],  # 1 kWh sold
            2: [1500.0, 1500.0, 0.0, 0.0],  # 3 kWh LPG bought
            3: [0.0, 0.0, 0.0, 0.0],  # 0 kWh LPG sold
        }
    )
    frozen_records = tuple(wrapper.economics_record(outputs, frame) for wrapper in wrappers)
    frozen_input = EconomicsInput(
        results=frame,
        outputs=tuple(output.to_record() for output in outputs),
        components=frozen_records,
        run_parameters=RunParameters.from_simulation_parameters(params),
        port_energies=PortEnergies(),
    )
    _assert_no_live_objects(frozen_input)

    frozen_eval = bridge.build_evaluation_inputs(frozen_input)
    live_eval = bridge.build_evaluation_inputs(wrappers, outputs, frame, params, port_energies=PortEnergies())

    assert serialization.inputs_to_json(frozen_eval) == serialization.inputs_to_json(live_eval)
    assert [(b.carrier, b.energy_bought_in_kwh, b.energy_sold_in_kwh, b.annual_peak_in_kw) for b in frozen_eval.billing] == [
        (EnergyCarrier.ELECTRICITY, pytest.approx(5.0), pytest.approx(1.0), pytest.approx(8.0)),
        (EnergyCarrier.LPG, pytest.approx(3.0), pytest.approx(0.0), pytest.approx(0.0)),
    ]

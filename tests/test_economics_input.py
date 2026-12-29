"""Seam and contract tests for frozen ``EconomicsInput`` (hisim-seam-economics-input-5d07).

Verifies:
1. Importing ``hisim.postprocessing.postprocessing_main`` in a clean subprocess loads no ``hisim.economics`` module.
2. Importing ``hisim.setup_rules.components`` in a clean subprocess loads no ``hisim.economics`` module.
3. ``EconomicsInput`` frozen by ``Simulator.freeze_economics_input`` holds no live ``Component``,
   ``ComponentWrapper``, or ``ConfigBase`` instances.
4. End-to-end simulation with lifecycle costs and KPIs writes ``economic_inputs.json``, ``lifecycle_costs.json``,
   and ``all_kpis.json``, with the frozen ``EconomicsInput`` path producing byte-identical ``economic_inputs.json``
   to legacy live-wrapper extraction.
5. ``lifecycle_costs_required=True`` raises ``LifecycleCostEngineError`` on non-``CostDataError`` failure,
   ``CostDataError`` propagates regardless, and ``lifecycle_costs_required=False`` logs and continues; the same holds for a
   failure while the input is frozen.
6. The billing interval, the country and the declared facts reach the evaluation from the frozen record alone.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional, Set
from unittest import mock

import pandas as pd
import pytest

from hisim import loadtypes as lt
from hisim.component import Component, ComponentOutput, DataSourceComponent, SingleTimeStepValues
from hisim.component_wrapper import ComponentWrapper
from hisim.components.electricity_meter import ElectricityMeter, ElectricityMeterConfig
from hisim.components.random_numbers import RandomNumbers, RandomNumbersConfig
from hisim.components.sumbuilder import SumBuilderConfig, SumBuilderForTwoInputs
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.contracts.cost_errors import CostDataError, LifecycleCostEngineError
from hisim.contracts.cost_facts import ComponentCostFacts, CostRelevance
from hisim.contracts.economics_input import EconomicsInput
from hisim.contracts.energy_ports import MeteredExchange
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.contracts.port_energies import LoopTag, PortEnergies
from hisim.contracts.run_record import RunParameters
from hisim.contracts.setup_kind import SetupKind
from hisim.contracts.tariffs import CapacityCharge
from hisim.economics import bridge, serialization
from hisim.postprocessing.energy_balance import EnergyBalanceReport
from hisim.postprocessing.energy_balance.ports import DeclaredPorts
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import FigureFormat, SimulationParameters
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


def _probe_simulator(tmp_path: Path, options: list[PostProcessingOptions]) -> Simulator:
    """Return a one-day demo run of a random source, a priced probe and their sum, writing to ``tmp_path / "run_out"``."""
    params = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=3600)
    params.result_directory = str(tmp_path / "run_out")
    params.post_processing_options = list(options)
    simulator: Simulator = Simulator(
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
    return simulator


def test_frozen_economics_input_holds_no_live_objects_and_matches_legacy_extract(tmp_path: Path) -> None:
    """Frozen ``EconomicsInput`` contains zero live objects and yields byte-identical ``economic_inputs.json``."""
    simulator = _probe_simulator(
        tmp_path,
        [
            PostProcessingOptions.COMPUTE_LIFECYCLE_COSTS,
            PostProcessingOptions.COMPUTE_KPIS,
            PostProcessingOptions.WRITE_KPIS_TO_JSON,
        ],
    )
    params = simulator._simulation_parameters  # pylint: disable=protected-access
    # No component of this run declares a port, so the balance is given a record that can be recognised.
    of_the_balance = PortEnergies(loop_tags=(LoopTag("SumAB", "space_heating", lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT, supplies=False),))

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
        with mock.patch.object(EnergyBalanceReport, "port_energies", return_value=of_the_balance):
            simulator.run_all_timesteps()

    assert len(captured_inputs) == 1
    assert captured_inputs[0].port_energies == of_the_balance
    result_dir = Path(params.result_directory)
    for filename in ("economic_inputs.json", "lifecycle_costs.json", "all_kpis.json"):
        assert (result_dir / filename).is_file(), f"Missing expected output {filename}"

    frozen_eval = bridge.build_evaluation_inputs(captured_inputs[0])
    frozen_extract_json = json.dumps(serialization.inputs_to_json(frozen_eval), sort_keys=True)
    assert frozen_extract_json == legacy_extract_json[0]

    lifecycle = json.loads((result_dir / "lifecycle_costs.json").read_text(encoding="utf-8"))
    assert "greenfield_gross" in lifecycle
    assert "ProbePV" in lifecycle["greenfield_gross"]["npv_by_component"]
    assert [(facts.subject, facts.facts.size) for facts in frozen_eval.cost_facts] == [("ProbePV", 6.0)]
    kpis = json.loads((result_dir / "all_kpis.json").read_text(encoding="utf-8"))
    assert "Total electricity consumption" in kpis["BUI1"]["General"]


def test_a_failure_while_the_input_is_frozen_follows_the_same_policy(tmp_path: Path) -> None:
    """Catches a fault in a component's cost hook that is swallowed, or reported as one of the engine."""
    hook = mock.patch.object(_PricedProbeComponent, "get_cost_facts", side_effect=KeyError("rated_power"))
    options = [PostProcessingOptions.COMPUTE_LIFECYCLE_COSTS]

    plain_run = _probe_simulator(tmp_path / "plain", options)
    with hook, mock.patch("hisim.log.error") as logged:
        plain_run.run_all_timesteps()
    message = logged.call_args.args[0]
    assert "collecting the input of the lifecycle cost engine failed" in message
    assert "KeyError: 'rated_power'" in message
    assert "economics_record" in message, "the traceback leads to the hook"
    assert (tmp_path / "plain" / "run_out" / "finished.flag").is_file()
    assert not (tmp_path / "plain" / "run_out" / "economic_inputs.json").exists()

    requiring_run = _probe_simulator(tmp_path / "required", options)
    requiring_run._simulation_parameters.require_lifecycle_costs()  # pylint: disable=protected-access
    with hook, pytest.raises(LifecycleCostEngineError, match="collecting the input of the lifecycle cost engine failed: KeyError"):
        requiring_run.run_all_timesteps()


def test_a_run_without_costs_does_not_work_out_the_port_energies(tmp_path: Path) -> None:
    """Catches every plain run summing each port's steps for a record nobody reads."""
    with mock.patch.object(EnergyBalanceReport, "port_energies") as port_energies:
        _probe_simulator(tmp_path, []).run_all_timesteps()
    port_energies.assert_not_called()


def test_the_frozen_record_bills_the_peak_over_the_interval_of_the_contract() -> None:
    """Catches a frozen run billed on 15 minutes, or in the country Germany, whatever the run says.

    The meter draws 4, 8, 4 and 4 kW in four quarter hours. A contract with a 60-minute interval bills their mean, 5 kW; the
    default of 15 minutes would bill 8 kW.
    """
    from hisim.components.tariff_provider import TariffProvider, TariffProviderConfig

    params = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=900)
    params.country = "AT"
    meter = ElectricityMeter(my_simulation_parameters=params, config=ElectricityMeterConfig.preset_standard("ElectricityMeter"))
    provider = TariffProvider(my_simulation_parameters=params, config=TariffProviderConfig.get_default_config())
    provider.contract = dataclasses.replace(
        provider.contract, capacity_charge=CapacityCharge(billing_interval_in_minutes=60)
    )
    outputs = list(meter.outputs)
    drawn_in_watt = [4000.0, 8000.0, 4000.0, 4000.0]
    series_by_output = {meter.ElectricityFromGridInWatt: drawn_in_watt, meter.ElectricityFromGrid: [power / 4 for power in drawn_in_watt]}
    frame = pd.DataFrame({column: series_by_output.get(output.field_name, [0.0] * 4) for column, output in enumerate(outputs)})
    wrappers = [ComponentWrapper(component, is_cachable=False, connect_automatically=False) for component in (meter, provider)]
    frozen = EconomicsInput(
        results=frame,
        outputs=tuple(output.to_record() for output in outputs),
        components=tuple(wrapper.economics_record() for wrapper in wrappers),
        run_parameters=RunParameters.from_simulation_parameters(params),
        port_energies=PortEnergies(),
    )

    assert [billing.annual_peak_in_kw for billing in bridge.build_evaluation_inputs(frozen).billing] == [pytest.approx(5.0)]
    assert bridge._resolve_economic_parameters(frozen).country == "AT"  # pylint: disable=protected-access


def test_a_frozen_input_takes_no_other_argument_beside_it() -> None:
    """Catches an argument that is ignored without a word because the frozen input states it too."""
    params = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=3600)
    frozen = EconomicsInput(
        results=pd.DataFrame(),
        outputs=(),
        components=(),
        run_parameters=RunParameters.from_simulation_parameters(params),
        port_energies=PortEnergies(),
    )
    with pytest.raises(TypeError, match="port_energies"):
        bridge.build_evaluation_inputs(frozen, port_energies=PortEnergies())
    with pytest.raises(TypeError, match="generate_report"):
        bridge.compute_lifecycle_costs(frozen, generate_report=True)
    with pytest.raises(TypeError, match="Wrapped components need"):
        bridge.build_evaluation_inputs([], [], pd.DataFrame(), params)
    bridge._refuse_live_arguments(port_energies=None, audit_heatmap=False)  # pylint: disable=protected-access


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
        with mock.patch("hisim.log.error") as logged:
            Simulator.compute_lifecycle_costs(optional_input)
    message = logged.call_args.args[0]
    assert "the lifecycle cost engine failed" in message
    assert "RuntimeError: engine exploded" in message

    with mock.patch("hisim.economics.bridge.compute_lifecycle_costs", side_effect=CostDataError("bad catalog")):
        with pytest.raises(CostDataError, match="bad catalog"):
            Simulator.compute_lifecycle_costs(optional_input)


def test_a_run_with_costs_draws_the_chart_of_the_costs(tmp_path: Path) -> None:
    """Catches a chart that is not drawn after the cost engine, or not in the figure format of the run."""
    simulator = _probe_simulator(tmp_path, [PostProcessingOptions.COMPUTE_LIFECYCLE_COSTS, PostProcessingOptions.PLOT_SYSTEM_OVERVIEW])
    simulator._simulation_parameters.figure_format = FigureFormat.JPG  # pylint: disable=protected-access
    simulator.run_all_timesteps()
    assert (tmp_path / "run_out" / "overview_charts" / "overview_09_economics_waterfall_bubbles.jpg").is_file()


def test_a_run_that_asks_only_for_the_costs_draws_no_chart(tmp_path: Path) -> None:
    """Catches the chart in a run without the option of the overview charts."""
    _probe_simulator(tmp_path, [PostProcessingOptions.COMPUTE_LIFECYCLE_COSTS]).run_all_timesteps()
    assert (tmp_path / "run_out" / "lifecycle_costs.json").is_file() and not (tmp_path / "run_out" / "overview_charts").exists()


@pytest.mark.parametrize(
    ("broken", "options", "reason"),
    [
        (None, [], "did not ask"),
        ("hisim.economics.bridge.compute_lifecycle_costs", [PostProcessingOptions.COMPUTE_LIFECYCLE_COSTS], "calculation of the lifecycle costs failed"),
        ("hisim.economics.cost_overview.cost_overview_of", [PostProcessingOptions.COMPUTE_LIFECYCLE_COSTS], "engine exploded"),
    ],
)
def test_a_run_without_the_chart_of_the_costs_ends_and_says_why(
    tmp_path: Path, broken: Optional[str], options: list[PostProcessingOptions], reason: str
) -> None:
    """Catches a chart left out without its own reason: nobody asked for the costs, or their calculation or their sums failed."""
    simulator = _probe_simulator(tmp_path, [PostProcessingOptions.PLOT_SYSTEM_OVERVIEW, *options])
    failure = mock.patch(broken, side_effect=RuntimeError("engine exploded")) if broken else contextlib.nullcontext()
    with failure, mock.patch("hisim.log.information") as logged:
        simulator.run_all_timesteps()
    assert [reason in call.args[0] for call in logged.call_args_list if "econ_waterfall" in call.args[0]] == [True]
    assert not list((tmp_path / "run_out").rglob("overview_09*")) and (tmp_path / "run_out" / "finished.flag").is_file()


class _TwiceMetered(ElectricityMeter):
    """An electricity meter that declares its grid exchange twice, which would be counted and billed twice."""

    cost_relevance = CostRelevance.METER

    def metered_exchanges(self) -> tuple[MeteredExchange, ...]:
        """The one exchange of the meter, two times."""
        return super().metered_exchanges() * 2


def test_a_carrier_declared_twice_ends_as_an_unresolved_subject_of_the_frozen_run() -> None:
    """The record keeps the refusal, so the cost engine names the meter as for any other fault; the energy balance refuses it too."""
    params = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=900)
    meter = _TwiceMetered(my_simulation_parameters=params, config=ElectricityMeterConfig.preset_standard("ElectricityMeter"))
    frame = pd.DataFrame({column: [1000.0] * 4 for column in range(len(meter.outputs))})
    record = ComponentWrapper(meter, is_cachable=False, connect_automatically=False).economics_record()
    frozen_input = EconomicsInput(
        results=frame,
        outputs=tuple(output.to_record() for output in meter.outputs),
        components=(record,),
        run_parameters=RunParameters.from_simulation_parameters(params),
        port_energies=PortEnergies(),
    )

    inputs = bridge.build_evaluation_inputs(frozen_input)

    assert record.metered_exchanges == () and inputs.billing == [] and inputs.cost_facts == []
    ((subject, reason),) = [(unresolved.subject, unresolved.reason) for unresolved in inputs.unresolved_subjects]
    assert subject == "ElectricityMeter" and "ElectricityMeter declares two metered exchanges of one carrier" in reason
    for refused_by_the_balance in (meter.run_record, lambda: DeclaredPorts.read_meters(frame, meter.outputs, [meter], 900)):
        with pytest.raises(ValueError, match="ElectricityMeter declares two metered exchanges of one carrier"):
            refused_by_the_balance()


def test_component_wrapper_freezes_metered_exchanges_and_bills_identically() -> None:
    """`ComponentWrapper.economics_record` freezes `metered_exchanges()` so frozen billing matches live billing."""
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
    frozen_records = tuple(wrapper.economics_record() for wrapper in wrappers)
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

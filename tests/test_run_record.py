"""Unit tests for frozen run-record contracts and ``Component.run_record`` (hisim-seam-run-record-8c2e)."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import FrozenInstanceError, dataclass
from pathlib import Path
from typing import ClassVar, List, Tuple

import pandas as pd
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.example_component import ExampleComponent
from hisim.components.weather import LocationEnum, Weather, WeatherConfig
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import ComponentKind, EnergyPort, FluidLoop, LoopFluid, LoopQuantity, MeteredExchange
from hisim.contracts.kpi_structure import KpiEntry, KpiTagEnumClass
from hisim.contracts.run_record import (
    ComponentOutputRecord,
    PostProcessingInput,
    RunParameters,
)
from hisim.contracts.setup_kind import SetupKind
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base


@dataclass
class _LoopDeviceConfig(ConfigBase):
    """Minimal configuration for ``_LoopDevice``."""

    MAIN_CLASS: ClassVar[str] = "tests.test_run_record._LoopDevice"


@dataclass
class _StubMeterConfig(ConfigBase):
    """Minimal configuration for ``_StubMeter``."""

    MAIN_CLASS: ClassVar[str] = "tests.test_run_record._StubMeter"


class _LoopDevice(cp.PhysicsComponent):
    """Synthetic physics component with an energy port, a fluid loop, a wired input, and one KPI."""

    cost_relevance = CostRelevance.FREE_OF_COST

    def __init__(self, params: SimulationParameters, name: str = "LoopDevice") -> None:
        config = _LoopDeviceConfig(component_id=ComponentID(name=name))
        super().__init__(
            name=name,
            my_simulation_parameters=params,
            my_config=config,
            my_display_config=DisplayConfig(),
        )
        loop = FluidLoop(
            "space_heating",
            carrier=lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT,
            fluid=LoopFluid.WATER,
            supplies=True,
            may_cool=False,
            pumps=True,
        )
        self.flow_in = self.add_input(self.component_name, "FlowIn", lt.LoadTypes.WATER, lt.Units.KG_PER_SEC, False, fluid_loop=loop.flow_in)
        self.temp_in = self.add_input(self.component_name, "TempIn", lt.LoadTypes.WATER, lt.Units.CELSIUS, False, fluid_loop=loop.temperature_in)
        self.flow_out = self.add_output(
            self.component_name, "FlowOut", lt.LoadTypes.WATER, lt.Units.KG_PER_SEC, output_description="Flow out", fluid_loop=loop.flow_out
        )
        self.temp_out = self.add_output(
            self.component_name, "TempOut", lt.LoadTypes.WATER, lt.Units.CELSIUS, output_description="Temp out", fluid_loop=loop.temperature_out
        )
        self.power_out = self.add_output(
            self.component_name,
            "ElectricPower",
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            postprocessing_flag=[lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ELECTRICITY),
            output_description="Electric power",
        )

    def get_component_kpi_entries(self, all_outputs: List, postprocessing_results: pd.DataFrame) -> List[KpiEntry]:
        """Emit one synthetic KPI entry for freezing verification."""
        return [KpiEntry(name="Synthetic KPI", unit="kWh", value=12.5, tag=KpiTagEnumClass.GENERAL)]


class _StubMeter(cp.MeterComponent):
    """Synthetic meter declaring one metered electricity exchange."""

    cost_relevance = CostRelevance.METER
    MODELS_NO_DEVICE = True

    def __init__(self, params: SimulationParameters) -> None:
        config = _StubMeterConfig(component_id=ComponentID(name="StubMeter"))
        super().__init__(
            name="StubMeter",
            my_simulation_parameters=params,
            my_config=config,
            my_display_config=DisplayConfig(),
        )
        self.add_output(self.component_name, "FromGrid", lt.LoadTypes.ELECTRICITY, lt.Units.WATT, output_description="Import")
        self.add_output(self.component_name, "ToGrid", lt.LoadTypes.ELECTRICITY, lt.Units.WATT, output_description="Export")

    def metered_exchanges(self) -> Tuple[MeteredExchange, ...]:
        """Declare grid import and export."""
        return (MeteredExchange(lt.EnergyBalanceCarrier.ELECTRICITY, "FromGrid", "ToGrid"),)


def test_weather_run_record_freezes_identity_kind_exemption_and_location() -> None:
    """``Weather.run_record`` captures kind, exemption reason, and location as plain data."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    weather = Weather(
        my_simulation_parameters=params,
        config=WeatherConfig.for_location("Weather", location=LocationEnum.AACHEN, heating_reference_temperature_in_celsius=-7.0),
    )

    record = weather.run_record()

    assert record.component_name == "Weather"
    assert record.class_name == "Weather"
    assert record.class_path == "hisim.components.weather.Weather"
    assert record.component_kind is ComponentKind.DATA_SOURCE
    assert record.weather_location == "Aachen"
    assert record.energy_ports_exempt_because == Weather.ENERGY_PORTS_EXEMPT_BECAUSE
    assert record.kpi_entries is None
    assert len(record.outputs) == len(weather.outputs)
    assert all(isinstance(out, ComponentOutputRecord) for out in record.outputs)
    with pytest.raises(FrozenInstanceError):
        record.weather_location = "Other"  # type: ignore[misc]


def test_example_component_and_meter_run_records() -> None:
    """``ExampleComponent`` and a ``MeterComponent`` freeze their kinds, exchanges, and outputs."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    example = ExampleComponent(my_simulation_parameters=params, config=fft.sized_example_component_config())
    meter = _StubMeter(params)

    example_record = example.run_record()
    meter_record = meter.run_record()

    assert example_record.class_name == "ExampleComponent"
    assert example_record.component_kind is ComponentKind.PHYSICS
    assert example_record.weather_location is None
    assert meter_record.component_kind is ComponentKind.METER
    assert meter_record.metered_exchanges == (
        MeteredExchange(lt.EnergyBalanceCarrier.ELECTRICITY, "FromGrid", "ToGrid"),
    )


def test_loop_device_run_record_freezes_ports_wiring_and_kpis() -> None:
    """``Component.run_record`` freezes fluid-loop port sets, wired inputs, and stamped KPIs."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    params.post_processing_options = [PostProcessingOptions.COMPUTE_KPIS]
    device = _LoopDevice(params)
    source_output = cp.ComponentOutput("Source", "Flow", lt.LoadTypes.WATER, lt.Units.KG_PER_SEC, component_id=ComponentID("Source"))
    device.flow_in.src_object_name = "Source"
    device.flow_in.src_field_name = "Flow"
    device.flow_in.source_output = source_output

    all_outputs = [source_output, *device.outputs]
    output_records = {id(output): output.to_record() for output in all_outputs}
    results = pd.DataFrame({output.get_pretty_name(): [1.0, 2.0] for output in all_outputs})

    record = device.run_record(
        all_outputs=all_outputs,
        postprocessing_results=results,
        include_kpis=True,
        output_records=output_records,
    )

    assert len(record.port_sets) == 1
    assert record.port_sets[0].label == "LoopDevice.space_heating"
    assert record.port_sets[0].pumped_flow_quantity is LoopQuantity.FLOW_OUT
    assert record.port_sets[0].channels[LoopQuantity.FLOW_OUT].field_name == "FlowOut"
    assert record.balance_port_sets == record.port_sets

    flow_input_record = next(inp for inp in record.inputs if inp.field_name == "FlowIn")
    assert flow_input_record.src_object_name == "Source"
    assert flow_input_record.src_field_name == "Flow"
    assert flow_input_record.source_output == output_records[id(source_output)]

    assert record.kpi_entries is not None
    assert len(record.kpi_entries) == 1
    assert record.kpi_entries[0].name == "Synthetic KPI"
    assert record.kpi_entries[0].source == device.kpi_source()

    run_params = RunParameters.from_simulation_parameters(params)
    pp_input = PostProcessingInput(
        results=results,
        outputs=tuple(output_records[id(output)] for output in all_outputs),
        components=(record,),
        run_parameters=run_params,
        setup_kind=SetupKind.DEMO,
    )
    assert pp_input.run_parameters.seconds_per_timestep == 3600
    assert pp_input.run_parameters.post_processing_options == (PostProcessingOptions.COMPUTE_KPIS,)
    updated = pp_input.with_component_kpis({"LoopDevice": ()})
    assert updated.components[0].kpi_entries == ()
    assert pp_input.components[0].kpi_entries is not None


def test_importing_postprocessing_loads_no_component_model_or_simulator() -> None:
    """Importing post-processing modules in a fresh interpreter loads no live component or simulator layer."""
    modules_to_import = (
        "hisim.postprocessing.postprocessing_main",
        "hisim.postprocessing.kpi_computation.kpi_preparation",
        "hisim.postprocessing.energy_balance.ports",
        "hisim.postprocessing.energy_balance.export",
        "hisim.postprocessing.system_chart",
        "hisim.postprocessing.chart_selection",
        "hisim.postprocessing.postprocessing_datatransfer",
    )
    forbidden_prefixes = (
        "hisim.component",
        "hisim.component_wrapper",
        "hisim.energy_port",
        "hisim.components",
        "hisim.config.channels",
        "hisim.simulator",
    )
    script = (
        "import importlib, json, sys\n"
        f"for name in {modules_to_import!r}:\n"
        "    importlib.import_module(name)\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    repo_root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    )
    loaded = json.loads(result.stdout)
    offending = [
        mod
        for mod in loaded
        if any(mod == prefix or mod.startswith(prefix + ".") for prefix in forbidden_prefixes)
    ]
    assert not offending, "Importing hisim.postprocessing loaded forbidden module(s): " + ", ".join(offending)

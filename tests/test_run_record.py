"""Unit tests for frozen run-record contracts and ``Component.run_record``."""

from __future__ import annotations

import dataclasses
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
from hisim.contracts.energy_ports import ComponentKind, EnergyPort, FluidLoop, FluidLoopError, LoopFluid, LoopQuantity, MeteredExchange
from hisim.contracts.kpi_structure import KpiEntry, KpiTagEnumClass
from hisim.contracts.run_record import ComponentOutputRecord, ComponentRunRecord, PostProcessingInput, RunParameters
from hisim.contracts.setup_kind import SetupKind
from hisim.postprocessing.energy_balance import DeclaredPorts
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
        """Report the sum of the device's own power column, so that a wrong list of outputs or a wrong table shows."""
        total = float(postprocessing_results.iloc[:, all_outputs.index(self.power_out)].sum())
        return [KpiEntry(name="Synthetic KPI", unit="kWh", value=total, tag=KpiTagEnumClass.GENERAL)]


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


def test_weather_run_record_freezes_identity_kind_and_exemption() -> None:
    """``Weather.run_record`` captures kind and exemption reason as plain data."""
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
    assert record.energy_ports_exempt_because == Weather.ENERGY_PORTS_EXEMPT_BECAUSE
    assert record.kpi_entries is None
    assert len(record.outputs) == len(weather.outputs)
    assert all(isinstance(out, ComponentOutputRecord) for out in record.outputs)
    with pytest.raises(FrozenInstanceError):
        record.component_name = "Other"  # type: ignore[misc]


def test_example_component_and_meter_run_records() -> None:
    """``ExampleComponent`` and a ``MeterComponent`` freeze their kinds, exchanges, and outputs."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    example = ExampleComponent(my_simulation_parameters=params, config=fft.sized_example_component_config())
    meter = _StubMeter(params)

    example_record = example.run_record()
    meter_record = meter.run_record()

    assert example_record.class_name == "ExampleComponent"
    assert example_record.component_kind is ComponentKind.PHYSICS
    assert meter_record.component_kind is ComponentKind.METER
    assert meter_record.metered_exchanges == (
        MeteredExchange(lt.EnergyBalanceCarrier.ELECTRICITY, "FromGrid", "ToGrid"),
    )


def test_an_output_record_holds_what_the_output_declares() -> None:
    """Every field of an output's record equals the live output's, also where the declaration departs from the defaults."""
    output = cp.ComponentOutput(
        "Battery",
        "StoredEnergy",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.WATT_HOUR,
        postprocessing_flag=[lt.InandOutputType.STORED_ENERGY_INCREASE],
        output_description="Stored energy",
        component_id=ComponentID("Battery", building="House"),
        may_be_non_finite=True,
        aggregation=lt.OutputAggregation.LAST,
    )
    output.display_name = "Energy in the battery"
    device = _LoopDevice(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600))

    for live in (output, device.power_out, device.flow_out):
        record = live.to_record()
        for name, value in vars(record).items():
            expected = getattr(live, name)
            assert value == (tuple(expected) if isinstance(expected, list) else expected), name
        assert record.building_label == live.building_label
        assert record.get_pretty_name() == live.get_pretty_name()
        with pytest.raises(FrozenInstanceError):
            record.unit = lt.Units.WATT  # type: ignore[misc]
    assert output.to_record().postprocessing_flag == (lt.InandOutputType.STORED_ENERGY_INCREASE,)
    assert (
        ComponentOutputRecord.column_header("Battery", "Energy in the battery", lt.LoadTypes.ELECTRICITY, lt.Units.WATT_HOUR)
        == output.get_pretty_name()
        == "Battery - Energy in the battery [Electricity - Wh]"
    )


def test_an_input_record_holds_the_port_and_its_source() -> None:
    """An input's record equals the live input's fields; its source is a record too, and None when nothing is connected."""
    device = _LoopDevice(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600))
    device.flow_in.is_mandatory = True
    device.flow_in.src_object_name, device.flow_in.src_field_name = "Source", "Flow"
    device.flow_in.source_output = device.flow_out

    wired, unwired = device.flow_in.to_record(), device.temp_in.to_record()

    for record, live in ((wired, device.flow_in), (unwired, device.temp_in)):
        for name, value in vars(record).items():
            if name != "source_output":
                assert value == getattr(live, "loadtype" if name == "load_type" else name), name
    assert wired.fluid_loop is not None and wired.source_output == device.flow_out.to_record()
    assert unwired.source_output is None


def test_run_parameters_are_the_simulation_parameters() -> None:
    """Every field of the frozen run parameters equals the simulation parameter of the same name."""
    params = SimulationParameters.one_day_only(year=2019, seconds_per_timestep=900)
    params.result_directory = "results_of_the_run"
    params.multiple_buildings = True
    params.post_processing_options = [PostProcessingOptions.COMPUTE_KPIS, PostProcessingOptions.PLOT_LINE]
    params.require_lifecycle_costs()

    for name, value in vars(RunParameters.from_simulation_parameters(params)).items():
        expected = getattr(params, name)
        assert value == (tuple(expected) if isinstance(expected, list) else expected), name


def test_kpis_without_the_results_are_refused() -> None:
    """A record with KPIs needs the outputs and the result table; neither may be missing."""
    device = _LoopDevice(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600))
    with pytest.raises(ValueError, match="LoopDevice"):
        device.run_record(include_kpis=True, all_outputs=device.outputs)
    with pytest.raises(ValueError, match="LoopDevice"):
        device.run_record(include_kpis=True, postprocessing_results=pd.DataFrame())


@pytest.mark.parametrize(("names", "message"), [(["LoopDevice"], "missing: \\['StubMeter'\\]"), (["LoopDevice", "StubMeter", "Typo"], "unknown: \\['Typo'\\]")])
def test_kpi_entries_must_name_the_components_of_the_run(names: List[str], message: str) -> None:
    """A component without entries, or entries of a component that is not in the run, would be lost without a word."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    run = PostProcessingInput(
        results=pd.DataFrame(),
        outputs=(),
        components=(_LoopDevice(params).run_record(), _StubMeter(params).run_record()),
        run_parameters=RunParameters.from_simulation_parameters(params),
    )
    with pytest.raises(ValueError, match=message):
        run.with_component_kpis(dict.fromkeys(names, ()))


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
    results = pd.DataFrame({output.get_pretty_name(): [float(column), 10.0] for column, output in enumerate(all_outputs)})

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
    # the component itself and its record give the same loops
    assert ComponentRunRecord.port_sets_of(record) == record.port_sets
    assert [port_set.label for port_set in ComponentRunRecord.port_sets_of(device)] == ["LoopDevice.space_heating"]
    assert record.outputs == tuple(output_records[id(output)] for output in device.outputs)

    flow_input_record = next(inp for inp in record.inputs if inp.field_name == "FlowIn")
    assert flow_input_record.src_object_name == "Source"
    assert flow_input_record.src_field_name == "Flow"
    assert flow_input_record.source_output == output_records[id(source_output)]

    assert record.kpi_entries is not None
    assert len(record.kpi_entries) == 1
    assert (record.kpi_entries[0].name, record.kpi_entries[0].value) == ("Synthetic KPI", 13.0)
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


def test_a_loop_kept_out_of_the_balance_stays_in_the_record() -> None:
    """Catches a record that gives the rules about the water only the loops the balance books."""
    device = _LoopDevice(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600))
    device.port_sets_in_the_energy_balance = tuple  # type: ignore[method-assign]

    record = device.run_record()

    assert record.balance_port_sets == ()
    assert [port_set.label for port_set in ComponentRunRecord.port_sets_of(record)] == ["LoopDevice.space_heating"]
    assert DeclaredPorts.booked_port_sets_of(record) == DeclaredPorts.booked_port_sets_of(device) == ()


def test_contradicting_loops_of_a_record_are_refused() -> None:
    """Catches a record whose balance books a loop it does not declare, or a loop without its flow out, passed without a word."""
    record = _LoopDevice(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)).run_record()

    with pytest.raises(FluidLoopError, match="books the fluid loop LoopDevice.space_heating, which LoopDevice does not declare"):
        dataclasses.replace(record, port_sets=())
    (port_set,) = record.port_sets
    channels = dict(port_set.channels)
    del channels[LoopQuantity.FLOW_OUT]
    with pytest.raises(FluidLoopError, match="The record of the port set LoopDevice.space_heating lacks flow_out"):
        dataclasses.replace(port_set, channels=channels)


def test_importing_postprocessing_loads_no_component_model_or_simulator() -> None:
    """Importing every post-processing module in a fresh interpreter loads no live component or simulator layer."""
    forbidden_prefixes = (
        "hisim.component",
        "hisim.component_wrapper",
        "hisim.energy_port",
        "hisim.components",
        "hisim.config.channels",
        "hisim.simulator",
    )
    script = (
        "import importlib, json, pkgutil, sys\n"
        "import hisim.postprocessing as package\n"
        "for info in pkgutil.walk_packages(package.__path__, package.__name__ + '.'):\n"
        "    importlib.import_module(info.name)\n"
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
    assert "hisim.postprocessing.kpi_computation.compute_kpis" in loaded, "the scan found no post-processing modules"
    offending = [
        mod
        for mod in loaded
        if any(mod == prefix or mod.startswith(prefix + ".") for prefix in forbidden_prefixes)
    ]
    assert not offending, "Importing hisim.postprocessing loaded forbidden module(s): " + ", ".join(offending)

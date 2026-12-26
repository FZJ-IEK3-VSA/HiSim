"""The heat generators state their energy flows and close their balance (hisim-energy-sankeys-9uoo.4).

Every run checks the declared balances and fails when one does not close, so a run that finishes is one whose
generators close; ``EXPORT_ENERGY_BALANCE`` writes the report the tests read. Every check but the fuel-carrier
table's (``base``) runs a whole household, so those run in the ``extendedbase2`` shard: a winter day at 3600 s of
the gas, heat-pump, district-heating and electric-heating households for the ports, the first three weeks of January
of the solar-thermal one, in which its pump runs, the second January week at 900 s of each recorded generator
household, and the same week of the gas household for the boiler's combustion loss. Each generator declares what it
takes (fuel, electricity, district heat, ambient heat, solar), the heat it gives per use (space heating, hot water)
and what it loses; the Sankey links its fuel and electricity to the meter that reads them, which the carrier's supply
node or the grid feeds (owner decision Q-J; never to a controller, which is exempt), and the generator to its
storages, its loss nodes and the environment. The heat a generator gives to a storage or a distribution system is
the heat of its fluid loop, which both members tag on their channels (hydronic stage E,
hisim-hydronics-fxix.6): the buffer and the hot-water tank are declared nodes, and the distribution system without a
buffer (district heating) is undeclared until hisim-pnw7.
"""

import json
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Set, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.calculation_scope import CalculationScope
from hisim.energy_port import EnergyPort
from hisim.energy_system.assemblies.record import ImportRecord
from hisim.energy_system.executor import BuiltEnergySystem, EnergySystemExecutor, SimulationParametersReader, run_energy_system
from hisim.energy_system.groups import ExpansionRecord
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.model import EnergySystemFile
from hisim.simulationparameters import SimulationParameters

ROOT = Path(__file__).resolve().parents[1]

#: Per setup: the generator, the carriers it takes in, the carriers it gives out, and links its Sankey must show.
#: The fuel and the electricity come through the meter that reads them: the electricity meter reads every electricity
#: port by its role (spec §4.3, §4.4, §5.2); a loss passes its own loss node on its way to its boundary sink.
GENERATORS: Dict[str, Tuple[str, Set[str], Set[str], Set[Tuple[str, str, str]]]] = {
    "household_gas_building_sizer": (
        "heating-Boiler",
        {"natural_gas"},
        {"space_heating_heat", "domestic_hot_water_heat"},
        {
            ("natural_gas", "natural gas supply", "gas-GasMeter"),
            ("natural_gas", "gas-GasMeter", "heating-Boiler"),
            ("natural_gas", "heating-Boiler", "heating-Boiler · CombustionHeatLoss"),
            ("natural_gas", "heating-Boiler · CombustionHeatLoss", "heat loss to outdoors"),
            ("space_heating_heat", "heating-Boiler", "heating-Buffer"),
            ("domestic_hot_water_heat", "heating-Boiler", "dhw-DHWStorage"),
        },
    ),
    "household_heatpump_building_sizer": (
        "heating-HeatPump",
        {"electricity", "ambient_heat"},
        {"space_heating_heat", "domestic_hot_water_heat"},
        {
            ("ambient_heat", "ambient heat source", "heating-HeatPump"),
            ("electricity", "grid-ElectricityMeter", "heating-HeatPump"),
            ("electricity", "grid import", "grid-ElectricityMeter"),
            ("space_heating_heat", "heating-HeatPump", "heating-Buffer"),
            ("domestic_hot_water_heat", "heating-HeatPump", "dhw-DHWStorage"),
        },
    ),
    "household_district_heating_building_sizer": (
        "heating-Generator",
        {"district_heat"},
        {"space_heating_heat", "domestic_hot_water_heat"},
        {
            ("district_heat", "district heat supply", "district_heat-FuelMeter"),
            ("district_heat", "district_heat-FuelMeter", "heating-Generator"),
            ("domestic_hot_water_heat", "heating-Generator", "dhw-DHWStorage"),
            ("space_heating_heat", "heating-Generator", "HeatDistributionSystem"),
        },
    ),
    "household_electric_heating_building_sizer": (
        "heating-Heater",
        {"electricity"},
        {"space_heating_heat", "domestic_hot_water_heat"},
        {
            ("electricity", "grid-ElectricityMeter", "heating-Heater"),
            ("space_heating_heat", "heating-Heater", "Building"),
            ("domestic_hot_water_heat", "heating-Heater", "dhw-DHWStorage"),
        },
    ),
    "household_gas_solar_thermal_building_sizer": (
        "solar-Collector",
        # the second January week is too dull for the pump to run: the collector loses all its solar
        {"solar"},
        set(),
        {
            ("solar", "sun", "solar-Collector"),
            ("solar", "solar-Collector", "solar-Collector · CollectorHeatLoss"),
            ("solar", "solar-Collector · CollectorHeatLoss", "unconverted sunlight"),
        },
    ),
}


class ConfigOverrideExecutor(EnergySystemExecutor):
    """Builds an energy-system file with configuration fields of its expanded components replaced.

    An assembly offers only some of its members' fields as parameters. A test that needs another one names the member,
    for example ``{"heating-HeatPump": {"heating_rod_rated_electrical_power_in_watt": 0.0}}``.
    """

    def __init__(self, config_overrides: Mapping[str, Mapping[str, Any]], **arguments: Any) -> None:
        """Take the overrides, by component name, and the arguments of the executor."""
        super().__init__(**arguments)
        self.config_overrides = config_overrides

    @classmethod
    def build_file(
        cls, energy_system: Path, parameters: SimulationParameters, config_overrides: Mapping[str, Mapping[str, Any]]
    ) -> BuiltEnergySystem:
        """Build the file ``energy_system`` with the overrides, without a simulation."""
        model = load_energy_system(energy_system)
        return cls(
            config_overrides,
            model=model,
            simulation_parameters=parameters,
            source_directory=str(energy_system.parent),
            source_filename=energy_system.stem,
            source_energy_system=str(energy_system),
        ).build()

    @classmethod
    def run_file(
        cls, energy_system: Path, parameters: Path, results: Path, config_overrides: Mapping[str, Mapping[str, Any]]
    ) -> BuiltEnergySystem:
        """Run the file ``energy_system`` with the overrides over the period of ``parameters`` into ``results``."""
        with CalculationScope.open(label=str(energy_system), run_directory=str(results)):
            simulation_parameters = SimulationParametersReader.read(parameters)
            simulation_parameters.result_directory = str(results)
            built = cls.build_file(energy_system, simulation_parameters, config_overrides)
            built.simulator.run_all_timesteps()
        return built

    def expand(self) -> Tuple[EnergySystemFile, ExpansionRecord, ImportRecord]:
        """Expand imports and groups, then replace the fields of the expanded component entries."""
        expanded, expansion, imports = super().expand()
        components = dict(expanded.components)
        for component, fields in self.config_overrides.items():
            entry = components[component]
            components[component] = entry.model_copy(update={"config": {**entry.config, **fields}})
        return expanded.model_copy(update={"components": components}), expansion, imports


def energy_system_path(setup: str) -> Path:
    """Return the energy-system file of ``setup``: the composed file where there is one, else the flat file."""
    composed = ROOT / "energy_systems" / f"{setup}.composed.energy_system.yaml"
    if composed.exists():
        return composed
    return ROOT / "energy_systems" / f"{setup}.energy_system.yaml"


def run_household(
    directory: Path,
    setup: str = "household_gas_building_sizer",
    start: str = "2021-01-10",
    end: str = "2021-01-17",
    seconds_per_timestep: int = 900,
    predefined_profile: bool = True,
    post_processing_options: Sequence[str] = ("EXPORT_ENERGY_BALANCE",),
    config_overrides: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Path:
    """Run a recorded household from ``start`` to ``end`` (midnight to midnight) and return its results.

    The defaults are the second January week of 2021 at 900 s, offline, writing the balance report and the Sankeys
    only: the occupancy reads a predefined profile instead of running the LoadProfileGenerator. A household with a car
    keeps its local LoadProfileGenerator run (``predefined_profile=False``), because only that run publishes the car's
    driving profile. ``config_overrides`` sets configuration fields of expanded components before the run, by
    component name, for example ``{"HeatDistributionController": {"cooling_enabled": True}}``.
    """
    source_text = energy_system_path(setup).read_text(encoding="utf-8")
    if predefined_profile:
        source_text = source_text.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE")
    energy_system = directory / "household.energy_system.yaml"
    energy_system.write_text(source_text, encoding="utf-8")
    parameters = directory / "period.simulation.yaml"
    parameters.write_text(
        f"start_date: '{start}T00:00:00'\n"
        f"end_date: '{end}T00:00:00'\n"
        f"seconds_per_timestep: {seconds_per_timestep}\n"
        "country: DE\n"
        "logging_level: 3\n"
        f"post_processing_options: [{', '.join(post_processing_options)}]\n",
        encoding="utf-8",
    )
    results = directory / "results"
    if config_overrides:
        ConfigOverrideExecutor.run_file(energy_system, parameters, results, config_overrides)
    else:
        run_energy_system(energy_system, parameters, result_directory=str(results))
    return results


def balance_entry(results: Path, component: str) -> Dict[str, Any]:
    """One component's entry of the run's balance report."""
    report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    assert report["verdict"] == "closes"
    entries: Dict[str, Dict[str, Any]] = {entry["component"]: entry for entry in report["components"]}
    return entries[component]


def port_roles(entry: Dict[str, Any]) -> Dict[str, Tuple[str, str]]:
    """A component's declared ports as ``output -> (role, carrier)``."""
    return {port["output"]: (port["role"], port["carrier"]) for port in entry["ports"]}


def sankey_links(results: Path) -> Set[Tuple[str, str, str]]:
    """Every link of every carrier's view of the Sankey graph as (carrier, source, target)."""
    diagrams: Dict[str, Any] = json.loads((results / "energy_sankeys" / "energy_sankey.json").read_text("utf-8"))
    links = set()
    for carrier, diagram in diagrams.items():
        if carrier == "overall":
            continue
        names = [node["name"] for node in diagram["nodes"]]
        links |= {(carrier, names[link["source"]], names[link["target"]]) for link in diagram["links"]}
    return links


#: Per fast setup: the generator and its ports as ``output -> (role, carrier)``; a loop is named by its mass flow.
FAST_PORTS: Dict[str, Tuple[str, Dict[str, Tuple[str, str]]]] = {
    "household_gas_building_sizer": (
        "heating-Boiler",
        {
            "EnergyDemandSh": ("consumption", "natural_gas"),
            "EnergyDemandDhw": ("consumption", "natural_gas"),
            "loop heating-Boiler.WaterOutputMassFlowSh": ("production", "space_heating_heat"),
            "loop heating-Boiler.WaterOutputMassFlowDhw": ("production", "domestic_hot_water_heat"),
            "CombustionHeatLoss": ("loss", "natural_gas"),
        },
    ),
    "household_heatpump_building_sizer": (
        "heating-HeatPump",
        {
            "ElectricalInputPowerSH": ("consumption", "electricity"),
            "ElectricalInputPowerDHW": ("consumption", "electricity"),
            "ElectricalInputPowerForCooling": ("consumption", "electricity"),
            "ElectricalInputPowerBrinePump": ("consumption", "electricity"),
            "ElectricalInputPowerHeatingRod": ("consumption", "electricity"),
            "HeatFromAmbientInWatt": ("consumption", "ambient_heat"),
            "HeatToAmbientInWatt": ("production", "ambient_heat"),
            "ElectricityLostInWatt": ("loss", "electricity"),
            "DefrostHeatToAmbientInWatt": ("loss", "ambient_heat"),
            "StartUpLossPowerInWatt": ("loss", "electricity"),
            "loop heating-HeatPump.MassFlowOutputSH": ("production", "space_heating_heat"),
            "loop heating-HeatPump.MassFlowOutputDHW": ("production", "domestic_hot_water_heat"),
        },
    ),
    # The district heat comes in on the two metered energy outputs, not on DistrictHeatDrawn, their unread sum. The
    # space-heating circuit runs at the distribution system's flow, which the substation reads.
    "household_district_heating_building_sizer": (
        "heating-Generator",
        {
            "ThermalOutputShEnergy": ("consumption", "district_heat"),
            "ThermalOutputDhwEnergy": ("consumption", "district_heat"),
            "loop HeatDistributionSystem.WaterMassFlowHDS": ("production", "space_heating_heat"),
            "loop heating-Generator.WaterOutputDhwMassFlowRate": ("production", "domestic_hot_water_heat"),
        },
    ),
    "household_electric_heating_building_sizer": (
        "heating-Heater",
        {
            "ElectricOutputShPower": ("consumption", "electricity"),
            "ElectricOutputDhwPower": ("consumption", "electricity"),
            "ThermalOutputShPower": ("production", "space_heating_heat"),
            "loop heating-Heater.WaterOutputDhwMassFlowRate": ("production", "domestic_hot_water_heat"),
        },
    ),
}


@pytest.mark.extendedbase2
@pytest.mark.parametrize("setup", sorted(FAST_PORTS))
def test_a_winter_day_runs_and_the_generator_declares_its_ports(setup: str, tmp_path: Path) -> None:
    """One winter day at 3600 s: the run finishing proves the generator closes; its ports are as declared."""
    generator, expected_ports = FAST_PORTS[setup]
    results = run_household(tmp_path, setup, start="2021-01-11", end="2021-01-12", seconds_per_timestep=3600)

    entry = balance_entry(results, generator)
    assert entry["verdict"] == "closes" and entry["worst_step"] is None
    assert port_roles(entry) == expected_ports
    assert entry["consumption_kwh"] > 1.0


@pytest.mark.base
def test_every_fuel_has_its_balance_carrier_and_the_table_is_read_only() -> None:
    """Each load type a generator burns maps to its carrier; anything else is refused; the table cannot change."""
    assert dict(EnergyPort.FUEL_CARRIERS) == {
        lt.LoadTypes.GAS: lt.EnergyBalanceCarrier.NATURAL_GAS,
        lt.LoadTypes.OIL: lt.EnergyBalanceCarrier.HEATING_OIL,
        lt.LoadTypes.PELLETS: lt.EnergyBalanceCarrier.PELLETS,
        lt.LoadTypes.WOOD_CHIPS: lt.EnergyBalanceCarrier.WOOD_CHIPS,
        lt.LoadTypes.GREEN_HYDROGEN: lt.EnergyBalanceCarrier.HYDROGEN,
        lt.LoadTypes.DIESEL: lt.EnergyBalanceCarrier.DIESEL,
        lt.LoadTypes.DISTRICTHEATING: lt.EnergyBalanceCarrier.DISTRICT_HEAT,
        lt.LoadTypes.ELECTRICITY: lt.EnergyBalanceCarrier.ELECTRICITY,
    }
    for load_type, carrier in EnergyPort.FUEL_CARRIERS.items():
        assert EnergyPort.carrier_of_fuel(load_type) is carrier
    with pytest.raises(ValueError, match="not a fuel with an energy-balance carrier"):
        EnergyPort.carrier_of_fuel(lt.LoadTypes.HEATING)
    with pytest.raises(TypeError):
        EnergyPort.FUEL_CARRIERS[lt.LoadTypes.HEATING] = lt.EnergyBalanceCarrier.SOLAR  # type: ignore[index]


@pytest.mark.extendedbase2
@pytest.mark.parametrize("setup", sorted(GENERATORS))
def test_the_generator_closes_and_links_its_carriers(setup: str, tmp_path: Path) -> None:
    """The run passes; the generator closes, takes and gives its carriers, and is linked.

    It closes to a millionth of what it takes in: its heat is its loops' heat, derived from the converged flow
    and temperatures both ends read, while the generator booked its fuel or electricity on its last pass, which may
    have read a return temperature the other end moved by less than the simulator's convergence tolerance.
    """
    generator, carriers_in, carriers_out, expected_links = GENERATORS[setup]
    results = run_household(tmp_path, setup)

    entry = balance_entry(results, generator)
    assert entry["verdict"] == "closes"
    assert abs(entry["residual_kwh"]) <= 1e-6 * entry["consumption_kwh"]
    assert entry["consumption_kwh"] > 1.0
    for carrier in carriers_in:
        assert entry["carriers"][carrier]["consumption_kwh"] > 0.0, carrier
    for carrier in carriers_out:
        assert entry["carriers"][carrier]["production_kwh"] > 0.0, carrier
    links = sankey_links(results)
    assert expected_links <= links
    report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    exempt = {item["component"] for item in report["exempt"]}
    assert exempt, "the controllers of the household are exempt"
    drawn = {node for _, source, target in links for node in (source, target)}
    assert not {name for name in drawn if name.removeprefix("undeclared: ") in exempt}
    if setup == "household_gas_building_sizer":
        # the boiler is the gas meter's one consumer and declares its fuel: the meter publishes what it reads
        meters = {meter["meter"]: meter for meter in report["meters"]}
        assert meters["gas-GasMeter"]["verdict"] == "agrees", meters["gas-GasMeter"]


@pytest.mark.extendedbase2
def test_a_solar_collector_whose_pump_runs_delivers_heat_and_closes(tmp_path: Path) -> None:
    """The pump runs on 20 January: the collector delivers hot-water heat and its pump's electricity is a loss.

    Not a summer day: a window that does not start on 1 January still reads the weather from 1 January
    (hisim-midyear-windows-9g2), so a June day is a January day in disguise and its pump stands. The first three weeks of January
    at 900 s hold the year's first day on which the pump delivers more than 0.5 kWh (20 January; the pump stands
    whenever the boiler has charged the tank above 60 °C).
    """
    results = run_household(
        tmp_path, "household_gas_solar_thermal_building_sizer", start="2021-01-01", end="2021-01-21"
    )
    entry = balance_entry(results, "solar-Collector")
    # to a millionth of what it takes in, as the generators above: the loop's heat is that of the converged flow and
    # temperatures, the change of the heat stored in the collector that of its last pass
    assert entry["verdict"] == "closes" and abs(entry["residual_kwh"]) <= 1e-6 * entry["consumption_kwh"]
    carriers = entry["carriers"]
    heat_out = carriers["domestic_hot_water_heat"]["production_kwh"]
    stored_change = carriers["domestic_hot_water_heat"]["stored_change_kwh"]
    assert heat_out > 0.5
    assert carriers["solar"]["consumption_kwh"] == pytest.approx(
        heat_out + carriers["solar"]["loss_kwh"] + stored_change, rel=1e-9
    )
    assert carriers["electricity"]["consumption_kwh"] > 0.0
    assert carriers["electricity"]["loss_kwh"] == pytest.approx(carriers["electricity"]["consumption_kwh"])
    links = sankey_links(results)
    assert ("domestic_hot_water_heat", "solar-Collector") in {(carrier, source) for carrier, source, _ in links}
    # the meter reads the pump's re-pointed electricity port directly, by its role (spec §5.2)
    assert ("electricity", "grid-ElectricityMeter", "solar-Collector") in links


@pytest.mark.extendedbase2
def test_a_boiler_loses_what_its_efficiency_does_not_convert(tmp_path: Path) -> None:
    """The combustion loss is the billed fuel times one minus the efficiency: 2 to 13 % of the gas in a week.

    The current condensing gas curve runs between 0.877 (full load, 60 °C return) and 0.978 (30 % load, 30 °C
    return) on the gross calorific value, so no step loses more than 12.3 % or less than 2.2 % of its gas.
    """
    results = run_household(tmp_path)
    boiler = balance_entry(results, "heating-Boiler")
    gas = boiler["carriers"]["natural_gas"]
    assert 0.02 * gas["consumption_kwh"] < gas["loss_kwh"] < 0.13 * gas["consumption_kwh"]
    # the heat out is its loops' heat from the converged values, within the convergence tolerance of its booking
    assert boiler["production_kwh"] == pytest.approx(gas["consumption_kwh"] - gas["loss_kwh"], rel=1e-9)

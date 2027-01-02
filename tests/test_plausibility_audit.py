"""Tests of ``scripts/plausibility_audit.py``: every check passes on a sound house and fails on the fault it is for."""

from __future__ import annotations

import json
from dataclasses import dataclass, field as dataclass_field, replace
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import pytest
import yaml

from hisim import log as hisim_log
from hisim.components.stratified_hot_water_storage import StratifiedHotWaterStorage, StratifiedHotWaterStorageConfig
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.port_energies import PeerKind, PortEnergies, PortEnergy
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.exports import write_cash_flow_timeline, write_lifecycle_costs_json
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext, Perspective
from hisim.economics.serialization import write_inputs
from hisim.loadtypes import ComponentType, EnergyBalanceCarrier, EnergyRole, Units
from hisim.postprocessing.overview_charts import runner as overview_runner
from hisim.postprocessing.overview_charts.common import OverviewChartContext, OverviewChartResult
from scripts import plausibility_audit
from scripts.plausibility_audit_lib import runner
from scripts.plausibility_audit_lib.catalogue import AuditLog, Check, Checks, Family
from scripts.plausibility_audit_lib.checks import run_checks
from scripts.plausibility_audit_lib.checks_comfort import RoomChecks
from scripts.plausibility_audit_lib.models import ScenarioAuditResult, ScenarioSpec, Severity
from scripts.plausibility_audit_lib.report import BaselineComparison, BeadStatus, ImageFindings, MarkdownReport
from scripts.plausibility_audit_lib.run_data import RunData


@dataclass
class House:
    """The content of one result directory, a year of an invented house in steps of an hour, before it is written.

    A heat pump heats the rooms from 0 to 12 o'clock and the hot water from 12 to 13 o'clock, all year.
    """

    HEAT_PUMP: ClassVar[str] = "heating-HeatPump"
    METER: ClassVar[str] = "grid-ElectricityMeter"
    TANK: ClassVar[str] = "dhw-DHWStorage"
    #: The part of the Sankey with the hot-water tank, which the heat pump charges.
    SANKEY: ClassVar[Dict[str, Any]] = {
        "nodes": [{"name": HEAT_PUMP, "kind": "component"}, {"name": TANK, "kind": "component"}, {"name": f"{TANK} · stored", "kind": "storage"}],
        "links": [
            {"source": source, "target": source + 1, "value_kwh": 9.0, "carrier": "domestic_hot_water_heat", "kind": kind, "label": "", "source_label": ""}
            for source, kind in enumerate(("link", "storage"))
        ],
    }

    results: pd.DataFrame
    monthly: pd.DataFrame
    kpis: Dict[Tuple[str, str], Dict[str, Any]]
    balance: Dict[str, Any]
    realized: Dict[str, Any]
    simulation: Dict[str, Any]
    panel: str
    economics: Optional[EvaluationInputs]
    files: Tuple[str, ...] = ()
    #: The KPIs of a second building, ``BUI2``; empty for the one house.
    second_building_kpis: Dict[Tuple[str, str], Dict[str, Any]] = dataclass_field(default_factory=dict)

    def set_column(self, component: str, field: str, values: Any) -> None:
        """Replace one result column of the house."""
        column = next(name for name in self.results.columns if name.startswith(f"{component} - {field} ["))
        self.results[column] = values

    def config(self, component: str) -> Dict[str, Any]:
        """Return the realized configuration of a component, to change it."""
        entry: Dict[str, Dict[str, Any]] = self.realized["components"][component]
        return entry["config"]

    def entry(self, component: str) -> Dict[str, Any]:
        """Return the balance entry of a component, to change it."""
        entries: List[Dict[str, Any]] = self.balance["components"]
        return next(entry for entry in entries if entry["component"] == component)

    def write(self, directory: Path) -> Path:
        """Write the files of the house into a directory and return it."""
        (directory / "energy_sankeys").mkdir(parents=True)
        for name in self.files:
            (directory / name).write_text("", encoding="utf-8")
        document: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for building, kpis in (("BUI1", self.kpis), ("BUI2", self.second_building_kpis)):
            for (name, source), entry in kpis.items():
                key = f"{name} ({source})" if source else name
                full = {"name": name, "nameOfSourceComponent": source or None, **entry}
                document.setdefault(building, {}).setdefault(str(entry["tag"]), {})[key] = full
        (directory / "all_kpis.json").write_text(json.dumps(document), encoding="utf-8")
        (directory / "balance_report.json").write_text(json.dumps(self.balance), encoding="utf-8")
        (directory / "energy_sankeys" / "energy_sankey.json").write_text(json.dumps({"overall": self.SANKEY}), encoding="utf-8")
        (directory / "energy_sankeys" / "overall.svg").write_text(self.panel, encoding="utf-8")
        (directory / "realized.energy_system.yaml").write_text(yaml.safe_dump(self.realized), encoding="utf-8")
        (directory / "realized.simulation.yaml").write_text(yaml.safe_dump(self.simulation), encoding="utf-8")
        if self.economics is not None:
            CleanHouse.write_economics(directory, self.economics)
        self.results.to_csv(directory / "all_results.csv")
        self.monthly.to_csv(directory / "all_results_monthly.csv")
        return directory


class CleanHouse:
    """Builds the house that passes every check."""

    STEPS: ClassVar[int] = 8760
    HEAT_IN_WATT: ClassVar[float] = 4000.0

    @classmethod
    def build(cls) -> House:
        """Return the sound house; a test spoils one thing of it."""
        return House(
            results=cls.results(), monthly=cls.monthly(), kpis=cls.kpis(), balance=cls.balance(), realized=cls.realized(),
            simulation={"start_date": "2021-01-01T00:00:00", "end_date": "2022-01-01T00:00:00", "seconds_per_timestep": 3600, "country": "DE"},
            panel="<svg xmlns='http://www.w3.org/2000/svg'><text>Peak grid import</text><text>5.00 kW</text>"
            "<text>Peak grid export</text><text>800 W</text></svg>",
            economics=cls.economics(),
        )

    @classmethod
    def results(cls) -> pd.DataFrame:
        """Return ``all_results.csv`` of the house."""
        hour = np.arange(cls.STEPS) % 24
        heats, charges = hour < 12, hour == 12
        outputs: Dict[Tuple[str, str], Any] = {
            ("Building", "TemperatureIndoorAir"): 20.5,
            ("Building", "SetHeatingTemperatureOfStepInCelsius"): 20.0,
            ("RoomThermostat", "SetHeatingTemperatureInCelsius"): 20.0,
            ("HeatDistributionSystem", "HeatDeliveredInWatt"): np.where(heats, cls.HEAT_IN_WATT, 0.0),
            ("HeatDistributionSystem", "WaterTemperatureDifference"): np.where(heats, 7.0, 0.0),
            (House.METER, "ElectricityFromGridInWatt"): np.where(hour == 3, 5000.0, 100.0),
            (House.METER, "ElectricityToGridInWatt"): np.where(hour == 14, 800.0, 0.0),
        }
        heat_pump: Dict[str, Any] = {
            "OnOffStateHeatpump": np.where(heats, 1.0, np.where(charges, 2.0, 0.0)),
            "CounterOnOff": np.arange(cls.STEPS) // 24 + 1,
            "ThermalOutputPowerSH": np.where(heats, cls.HEAT_IN_WATT, 0.0),
            "ThermalPowerDrawnForCooling": 0.0,
            "ThermalPowerDeliveredForSpaceHeating": np.where(heats, cls.HEAT_IN_WATT, 0.0),
            "ThermalOutputPowerDHW": np.where(charges, cls.HEAT_IN_WATT, 0.0),
            "ActualPartLoadRatioSh": np.where(heats, 0.5, 0.0),
            "ActualPartLoadRatioDhw": np.where(charges, 1.0, 0.0),
            "ElectricalInputPowerTotalHeatpump": np.where(heats | charges, cls.HEAT_IN_WATT / 4.0, 0.0),
            "ElectricalInputPowerForCooling": 0.0,
            "ElectricalPowerBrinePumpForCoolingInWatt": 0.0,
            "ElectricalInputPowerHeatingRod": 0.0,
            "TemperatureOutputDHW": np.where(charges, 55.0, 20.0),
            "MassFlowOutputDHW": np.where(charges, 0.2, 0.0),
            "DefrostTimeInSeconds": np.linspace(0.0, 7200.0, cls.STEPS),
            "DefrostEvents": np.arange(cls.STEPS) // 100,
            "DefrostHeatFromCircuitInWatt": 10.0,
        }
        outputs.update({(House.HEAT_PUMP, field): values for field, values in heat_pump.items()})
        index = pd.date_range("2021-01-01", periods=cls.STEPS, freq="h")
        return pd.DataFrame({f"{component} - {field} [Any - -]": values for (component, field), values in outputs.items()}, index=index, dtype=float)

    @staticmethod
    def monthly() -> pd.DataFrame:
        """Return ``all_results_monthly.csv`` of the house."""
        factors = {"PerformanceFactorSpaceHeating": 4.0, "PerformanceFactorHotWater": 3.0, "PerformanceFactorCooling": np.nan}
        columns = {f"{House.HEAT_PUMP} - {name} [Any - -]": value for name, value in factors.items()}
        return pd.DataFrame(columns, index=pd.date_range("2021-01-01", periods=12, freq="ME"))

    @staticmethod
    def kpis() -> Dict[Tuple[str, str], Dict[str, Any]]:
        """Return the KPIs of the house by name and reporting component."""
        rows = (
            ("Total energy from grid", House.METER, "Electricity Meter", "kWh", 1500.0),
            ("Max power from grid", House.METER, "Electricity Meter", "kW", 5.0),
            ("Max power to grid", House.METER, "Electricity Meter", "kW", 0.8),
            ("Residents' electricity consumption from grid", "Household", "Energy Management System", "kWh", 900.0),
            ("Heat pump electricity from grid", House.HEAT_PUMP, "Energy Management System", "kWh", 600.0),
            ("Standby heat loss of Hot water storage", "heating-Buffer", "Storage For Space Heating Hot Water", "kWh", 300.0),
            ("Battery losses", "", "Battery", "kWh", 150.0),
            ("Battery losses", "Battery", "Battery", "kWh", 150.0),
            ("Battery standby energy", "Battery", "Battery", "kWh", 50.0),
            ("Rooftop area", "Building", "Building", "m2", 100.0),
            ("Residents' total electricity consumption", "Household", "Residents", "kWh", 4000.0),
            ("Residents' total warm water energy consumption", "Household", "Residents", "kWh", 1500.0),
            ("Unmet DHW heat demand", House.TANK, "Storage For Domestic Hot Water", "kWh", 5.0),
            ("Heating output energy of SH heat pump", House.HEAT_PUMP, "Heat Pump For Space Heating", "kWh", 16000.0),
            ("Electrical input energy for heating of SH heat pump", House.HEAT_PUMP, "Heat Pump For Space Heating", "kWh", 4000.0),
            ("Heating output energy of DHW heat pump", House.HEAT_PUMP, "Heat Pump For Domestic Hot Water", "kWh", 1500.0),
            ("DHW heat pump total electricity consumption", House.HEAT_PUMP, "Heat Pump For Domestic Hot Water", "kWh", 500.0),
            ("Number of heat pump starts", House.HEAT_PUMP, "Heat Pump For Space Heating", "-", 365.0),
        )
        return {(name, source): {"tag": tag, "unit": unit, "value": value} for name, source, tag, unit, value in rows}

    @staticmethod
    def balance_entry(name: str, class_name: str, loss_in_kilowatt_hour: float, carriers: Dict[str, Dict[str, float]]) -> Dict[str, Any]:
        """Return the balance entry of a component that closes."""
        return {
            "component": name, "class": class_name, "verdict": "closes", "residual_percent": 0.01, "residual_kwh": 0.1, "failing_steps": 0,
            "consumption_kwh": 1000.0, "production_kwh": 1000.0, "loss_kwh": loss_in_kilowatt_hour, "stored_change_kwh": 0.0, "carriers": carriers,
        }

    @classmethod
    def balance(cls) -> Dict[str, Any]:
        """Return ``balance_report.json`` of the house. Its battery stands in the heated zone, so its loss heats the rooms."""
        return {
            "seconds_per_timestep": 3600, "timesteps": cls.STEPS, "verdict": "closes", "tolerance": {"annual_relative": 0.001},
            "loop_faults": [], "unlinked": [], "undeclared": [], "unmetered": {"enforced": True, "ports": []}, "links": [],
            "components": [
                cls.balance_entry("Building", "Building", 16000.0, {"space_heating_heat": {"consumption_kwh": 16000.0}}),
                cls.balance_entry("heating-Buffer", "SimpleHotWaterStorage", 300.0, {}),
                cls.balance_entry("Battery", "Battery", 0.0, {"room_heat": {"production_kwh": 200.0}}),
                cls.balance_entry("Boiler", "GenericBoiler", 50.0, {"natural_gas": {"consumption_kwh": 1000.0}, "space_heating_heat": {"production_kwh": 950.0}}),
            ],
            "meters": [{"meter": House.METER, "verdict": "agrees"}],
            "statistics": {
                "loops": {
                    "flow": {
                        "supplier": "heating-Buffer", "receiver": "HeatDistributionSystem", "hours_above_design_supply": 3.0,
                        "design_supply_limit_in_celsius": 35.0,
                    }
                },
                "states": {
                    "PV": {"ElectricityOutput": {"role": "electric_output_power", "module_area_in_square_metre": 50.0}},
                    House.TANK: {"Water": {"role": "storage_temperature", "hours_below_40_celsius": 5.0, "hours_at_or_above_60_celsius": 100.0}},
                },
                "site": {},
            },
        }

    @staticmethod
    def realized() -> Dict[str, Any]:
        """Return ``realized.energy_system.yaml`` of the house."""
        prefix = "hisim.components"
        components: Dict[str, Tuple[str, Dict[str, Any]]] = {
            "Building": (f"{prefix}.building.Building", {}),
            "HeatDistributionSystem": (f"{prefix}.heat_distribution_system.HeatDistribution", {"heating_system": "FLOORHEATING"}),
            House.HEAT_PUMP: (
                f"{prefix}.more_advanced_heat_pump.MoreAdvancedHeatPumpHPLib",
                {"fluid_primary_side": "air", "refrigerant": "R32", "minimum_thermal_output_power_in_watt": 2000.0},
            ),
            "heating-Buffer": (
                f"{prefix}.simple_water_storage.SimpleHotWaterStorage",
                {"heat_transfer_coefficient_in_watt_per_m2_per_kelvin": 1.0, "volume_heating_water_storage_in_liter": 200.0},
            ),
            "PV": (f"{prefix}.generic_pv_system.PVSystem", {"power_in_watt": 10000.0, "azimuth": 180.0, "tilt": 30.0}),
            "Battery": (f"{prefix}.advanced_battery_bslib.Battery", {"custom_battery_capacity_generic_in_kilowatt_hour": 5.0}),
        }
        return {"components": {name: {"class": path, "config": config} for name, (path, config) in components.items()}}

    @staticmethod
    def economics(price_in_euro_per_kilowatt: Optional[float] = None) -> EvaluationInputs:
        """Return the cost inputs of a house that buys a heat pump of 8 kW, at the database's price or at a stated one.

        The pump's ports state the 9,000 kWh it heats with, so its costs are heat costs.
        """
        facts = ComponentCostFacts(asset_class=ComponentType.HEAT_PUMP, size=8.0, size_unit=Units.KILOWATT)
        if price_in_euro_per_kilowatt is not None:
            price = UncertainValue.exact(8.0 * price_in_euro_per_kilowatt)
            facts = replace(facts, investment_cost_override_in_euro=price, override_source="a test")
        heating = PortEnergy(
            House.HEAT_PUMP, "Heat", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, None, "Building", PeerKind.COMPONENT, 9000.0
        )
        inputs = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[SubjectCostFacts(House.HEAT_PUMP, facts)],
            port_energies=PortEnergies(ports=(heating,)),
        )
        inputs.subsidy_context.building.construction_year = 1980
        inputs.subsidy_context.building.heated_floor_area_in_m2 = 120.0
        return inputs

    @staticmethod
    def write_economics(directory: Path, inputs: EvaluationInputs) -> None:
        """Evaluate the cost inputs with the engine and write the files the audit reads."""
        parameters = EconomicParameters(price_basis_year=2026)
        matrix = EconomicEvaluator(CostDatabase(), parameters).evaluate_matrix(inputs, [Perspective(id="gross", installation_context=InstallationContext.GREENFIELD)])
        write_lifecycle_costs_json(matrix, str(directory))
        write_cash_flow_timeline(matrix, str(directory))
        write_inputs(inputs, str(directory), country="DE")


def audit(house: House, directory: Path) -> AuditLog:
    """Write a house, read it back and run every check on it."""
    log = AuditLog("house")
    run_checks(RunData.load(house.write(directory)), log)
    return log


@pytest.mark.base
def test_the_sound_house_passes_every_check(tmp_path: Path) -> None:
    """Catches a check that fails or says nothing on a sound house: a false alarm, or a check that never runs."""
    log = audit(CleanHouse.build(), tmp_path / "house")
    assert not log.findings
    assert {entry.check_id for entry in log.skipped} - set(log.passed()) == {Checks.DEFROST_EVENTS.check_id}


@pytest.mark.base
def test_the_median_run_counts_the_starts_of_the_heat_pump(tmp_path: Path) -> None:
    """Every second day of 12 h of heating has no counted start and belongs to the run of the next day, so a run has 24 h."""
    house = CleanHouse.build()
    house.set_column(House.HEAT_PUMP, "OnOffStateHeatpump", np.where(np.arange(CleanHouse.STEPS) % 24 < 12, 1.0, 0.0))
    house.set_column(House.HEAT_PUMP, "CounterOnOff", (np.arange(CleanHouse.STEPS) // 24 + 1) // 2)
    log = audit(house, tmp_path / "house")
    assert log.metrics[f"heat_pump_median_run:{House.HEAT_PUMP}"] == pytest.approx(24.0 * 60.0)


@dataclass(frozen=True)
class Fault:
    """One thing wrong with the sound house, and the one check that must find it."""

    check: Check
    spoil: Callable[[House], None]


class Faults:
    """A fault for every check of the catalogue."""

    @staticmethod
    def balance(name: str, value: Any) -> Callable[[House], None]:
        """Return the fault of another value at the top level of the balance report."""
        return lambda house: house.balance.update({name: value})

    @staticmethod
    def kpi(name: str, source: str, value: float) -> Callable[[House], None]:
        """Return the fault of another value of a KPI."""
        return lambda house: house.kpis[(name, source)].update(value=value)

    @staticmethod
    def column(component: str, field: str, value: float, steps: slice = slice(None)) -> Callable[[House], None]:
        """Return the fault of another value of a result column in some steps, all of them by default."""

        def spoil(house: House) -> None:
            column = next(name for name in house.results.columns if name.startswith(f"{component} - {field} ["))
            house.results.iloc[steps, house.results.columns.get_loc(column)] = value

        return spoil

    @staticmethod
    def config(component: str, name: str, value: Any) -> Callable[[House], None]:
        """Return the fault of another value in a component's configuration."""
        return lambda house: house.config(component).update({name: value})

    @staticmethod
    def entry(component: str, **values: Any) -> Callable[[House], None]:
        """Return the fault of other values in a component's balance entry."""
        return lambda house: house.entry(component).update(values)

    @staticmethod
    def rename_kpi(house: House) -> None:
        """Misspell the name of a KPI."""
        house.kpis[("Total energy self-suffiency rate", "")] = {"tag": "General", "unit": "%", "value": 50.0}

    @staticmethod
    def short_runs(house: House) -> None:
        """Let the compressor cycle six times in every hour of space heating, on for half the time."""
        heats = np.arange(CleanHouse.STEPS) % 24 < 12
        house.set_column(House.HEAT_PUMP, "CounterOnOff", np.cumsum(np.where(heats, 6, 0)))
        house.set_column(House.HEAT_PUMP, "ThermalOutputPowerSH", np.where(heats, 1000.0, 0.0))

    @staticmethod
    def dead_events(house: House) -> None:
        """Count no defrosts in a run whose steps are short enough to count them."""
        house.simulation["part_load_above_seconds"] = 3600
        house.set_column(House.HEAT_PUMP, "DefrostEvents", 0.0)

    @staticmethod
    def price(price_in_euro_per_kilowatt: float) -> Callable[[House], None]:
        """Return the fault of a heat pump bought at another price."""
        return lambda house: setattr(house, "economics", CleanHouse.economics(price_in_euro_per_kilowatt))

    @staticmethod
    def maintenance(house: House) -> None:
        """Let the maintenance of the heat pump cost 3 % of its price a year."""
        assert house.economics is not None
        device = house.economics.cost_facts[0]
        house.economics.cost_facts[0] = SubjectCostFacts(
            device.subject, replace(device.facts, maintenance_rate_override=UncertainValue.exact(0.03), override_source="a test")
        )

    @staticmethod
    def no_construction_year(house: House) -> None:
        """Leave out the construction year the grant rules ask for."""
        assert house.economics is not None
        house.economics.subsidy_context.building.construction_year = None

    @classmethod
    def all(cls) -> List[Fault]:
        """Return every fault."""
        pump, meter = House.HEAT_PUMP, House.METER
        return [
            Fault(Checks.BALANCE_VERDICT, cls.balance("verdict", "does_not_close")),
            Fault(Checks.LOOP_FAULTS, cls.balance("loop_faults", [{"loop": "flow"}])),
            Fault(Checks.UNLINKED, cls.balance("unlinked", [{"port": "a"}])),
            Fault(Checks.UNMETERED, cls.balance("unmetered", {"enforced": False, "ports": [{"port": "a"}]})),
            Fault(Checks.UNDECLARED, cls.balance("undeclared", [{"component": "Mystery", "class": "Mystery"}])),
            Fault(Checks.COMPONENT_CLOSURE, cls.entry("Building", residual_percent=-0.2)),
            Fault(Checks.METER_AGREEMENT, cls.balance("meters", [{"meter": meter, "verdict": "does_not_agree"}])),
            Fault(Checks.RESULTS_FINITE, cls.column(meter, "ElectricityToGridInWatt", np.nan, slice(5, 6))),
            Fault(Checks.KPIS_FINITE, cls.kpi("Residents' total electricity consumption", "Household", float("inf"))),
            Fault(Checks.ROW_COUNT, lambda house: setattr(house, "results", house.results.iloc[:-1])),
            Fault(Checks.DEFROST_HEAT, cls.column(pump, "DefrostHeatFromCircuitInWatt", 0.0)),
            Fault(Checks.DEFROST_EVENTS, cls.dead_events),
            Fault(Checks.COOLING_SANKEY, lambda house: setattr(house, "files", ("energy_sankeys/cooling.html",))),
            Fault(Checks.EMS_GRID_IMPORT, cls.kpi("Residents' electricity consumption from grid", "Household", 1900.0)),
            Fault(Checks.BUFFER_LOSS, cls.kpi("Standby heat loss of Hot water storage", "heating-Buffer", 304.0)),
            Fault(Checks.BATTERY_LOSS, cls.kpi("Battery losses", "", 0.0)),
            Fault(Checks.SANKEY_PEAKS, lambda house: setattr(house, "panel", house.panel.replace("5.00 kW", "5.00 W"))),
            Fault(Checks.KPI_PEAKS, cls.column(meter, "ElectricityFromGridInWatt", 9000.0, slice(7, 8))),
            Fault(Checks.COP_FROM_RESULTS, cls.column(pump, "ElectricalInputPowerTotalHeatpump", 9000.0, slice(0, 700))),
            Fault(Checks.COP_OF_MONTHLY_FILE, lambda house: setattr(house, "monthly", house.monthly * 0.1)),
            Fault(Checks.KPI_SPELLING, cls.rename_kpi),
            Fault(Checks.KPI_NEGATIVE, lambda house: house.kpis.update({("Gas consumption", ""): {"tag": "General", "unit": "kWh", "value": -5.0}})),
            Fault(Checks.PLAUSIBILITY_RANGE, lambda house: house.balance["statistics"]["states"][House.TANK]["Water"].update(hours_below_40_celsius=90.0)),
            Fault(Checks.PV_ROOF_SHARE, lambda house: house.balance["statistics"]["states"]["PV"]["ElectricityOutput"].update(module_area_in_square_metre=60.0)),
            Fault(Checks.BATTERY_CAPACITY, cls.config("Battery", "custom_battery_capacity_generic_in_kilowatt_hour", 20.0)),
            Fault(Checks.BUFFER_U_VALUE, cls.config("heating-Buffer", "heat_transfer_coefficient_in_watt_per_m2_per_kelvin", 2.0)),
            Fault(Checks.BUFFER_LOSS_SHARE, cls.entry("Building", carriers={"space_heating_heat": {"consumption_kwh": 4000.0}})),
            Fault(Checks.SPF_SPACE_HEATING, cls.kpi("Heating output energy of SH heat pump", pump, 4000.0)),
            Fault(Checks.SPF_HOT_WATER, cls.kpi("Heating output energy of DHW heat pump", pump, 500.0)),
            Fault(Checks.GAS_BOILER_EFFICIENCY, cls.entry("Boiler", carriers={"natural_gas": {"consumption_kwh": 1.0}, "space_heating_heat": {"production_kwh": 1.2}})),
            Fault(Checks.INDOOR_MINIMUM, cls.column("Building", "TemperatureIndoorAir", 17.0, slice(0, 2))),
            Fault(Checks.INDOOR_COLD_HOURS, cls.column("Building", "TemperatureIndoorAir", 17.8, slice(0, 60))),
            Fault(Checks.INDOOR_HOT_HOURS, cls.column("Building", "TemperatureIndoorAir", 27.0, slice(0, 300))),
            Fault(Checks.EMITTER_ABOVE_DESIGN, lambda house: house.balance["statistics"]["loops"]["flow"].update(hours_above_design_supply=60.0)),
            Fault(Checks.EMITTER_DIFFERENCE, cls.column("HeatDistributionSystem", "WaterTemperatureDifference", 13.0, slice(0, 1))),
            Fault(Checks.HOT_WATER_UNMET, cls.kpi("Unmet DHW heat demand", House.TANK, 30.0)),
            Fault(Checks.HOT_WATER_SUPPLY_LIMIT, cls.column(pump, "TemperatureOutputDHW", 61.0, slice(12, 13))),
            Fault(Checks.HOT_WATER_SUPPLY_HOURS, cls.hot_supply_by_the_rod),
            Fault(Checks.RUN_LENGTH, cls.short_runs),
            Fault(Checks.STARTS, cls.kpi("Number of heat pump starts", pump, 3500.0)),
            Fault(Checks.UNIT_PRICE, cls.price(500.0)),
            Fault(Checks.MAINTENANCE_RATE, cls.maintenance),
            Fault(Checks.LIFECYCLE_REPORT_CHECKS, cls.implausible_heat_cost),
            Fault(Checks.SUBSIDY_CONTEXT, cls.no_construction_year),
        ]

    @staticmethod
    def hot_supply_by_the_rod(house: House) -> None:
        """Supply hot water at 70 °C with the backup rod, which is no fault of the compressor."""
        charges = np.arange(CleanHouse.STEPS) % 24 == 12
        house.set_column(House.HEAT_PUMP, "TemperatureOutputDHW", np.where(charges, 70.0, 20.0))
        house.set_column(House.HEAT_PUMP, "ElectricalInputPowerHeatingRod", np.where(charges, 500.0, 0.0))

    @staticmethod
    def implausible_heat_cost(house: House) -> None:
        """State a heat demand of 1 kWh a year, so that a kWh of heat costs thousands of euros."""
        assert house.economics is not None
        house.economics.annual_heat_demand_in_kwh = 1.0


@pytest.mark.base
@pytest.mark.parametrize("fault", Faults.all(), ids=lambda fault: fault.check.check_id)
def test_each_fault_is_found_by_its_check_and_by_no_other(fault: Fault, tmp_path: Path) -> None:
    """Catches a check that is blind to the fault it exists for, and one that reports another check's fault."""
    house = CleanHouse.build()
    fault.spoil(house)
    log = audit(house, tmp_path / "house")
    assert {(finding.check_id, finding.severity) for finding in log.findings} == {(fault.check.check_id, fault.check.severity)}


@pytest.mark.base
def test_standing_pipe_water_heat_with_zero_flow_does_not_trip_emitter_difference(tmp_path: Path) -> None:
    """Catches the emitter-difference check flagging a shut pump, or silently hiding a flowing over-limit fault."""
    house = CleanHouse.build()
    heats = np.arange(CleanHouse.STEPS) % 24 < 12
    house.results["HeatDistributionSystem - WaterMassFlowHDS [WarmWater - kg/s]"] = np.where(heats, 0.27, 0.0)
    house.set_column("HeatDistributionSystem", "HeatDeliveredInWatt", np.where(heats, CleanHouse.HEAT_IN_WATT, 150.0))
    house.set_column("HeatDistributionSystem", "WaterTemperatureDifference", np.where(heats, 7.0, 15.0))
    assert not audit(house, tmp_path / "clean_with_flow").findings

    # With the flow column present, an over-limit flowing heating step must still be flagged.
    faulty = CleanHouse.build()
    faulty.results["HeatDistributionSystem - WaterMassFlowHDS [WarmWater - kg/s]"] = np.where(heats, 0.27, 0.0)
    faulty.set_column("HeatDistributionSystem", "WaterTemperatureDifference", np.where(heats, 13.0, 0.0))
    faulty_log = audit(faulty, tmp_path / "faulty_with_flow")
    assert {(f.check_id, f.severity) for f in faulty_log.findings} == {
        (Checks.EMITTER_DIFFERENCE.check_id, Checks.EMITTER_DIFFERENCE.severity)
    }

    # With pipe-water storage present, cold-pipe warm-up and partial-step pipe-mean spikes (14.8 K) must not trip
    # EMITTER_DIFFERENCE while the emitters' own whole-step spread is 7.0 K; an actual 13.3 K emitter spread must trip.
    pipe_house = CleanHouse.build()
    pipe_house.results["HeatDistributionSystem - WaterMassFlowHDS [WarmWater - kg/s]"] = np.where(heats, 0.27, 0.0135)
    pipe_house.results["HeatDistributionSystem - ThermalEnergyIncreaseInPipeWater [Heating - Wh]"] = np.where(heats, 1500.0, 200.0)
    pipe_house.results["HeatDistributionSystem - ActualPartLoadRatio [Any - -]"] = np.where(heats, 1.0, 0.05)
    pipe_house.set_column("HeatDistributionSystem", "HeatDeliveredInWatt", np.where(heats, 7900.2, 570.0))
    pipe_house.set_column("HeatDistributionSystem", "WaterTemperatureDifference", 14.8)
    assert not audit(pipe_house, tmp_path / "cold_pipe_warmup").findings

    pipe_house.set_column("HeatDistributionSystem", "HeatDeliveredInWatt", np.where(heats, 15000.0, 570.0))
    pipe_fault_log = audit(pipe_house, tmp_path / "real_emitter_spread")
    assert {(f.check_id, f.severity) for f in pipe_fault_log.findings} == {
        (Checks.EMITTER_DIFFERENCE.check_id, Checks.EMITTER_DIFFERENCE.severity)
    }

    # Positive delivered heat with all-zero flow skips with the flowing-steps reason, not "deliver no heat".
    no_flow = CleanHouse.build()
    no_flow.results["HeatDistributionSystem - WaterMassFlowHDS [WarmWater - kg/s]"] = 0.0
    no_flow_log = audit(no_flow, tmp_path / "all_zero_flow")
    assert not no_flow_log.findings
    emitter_skips = [skip for skip in no_flow_log.skipped if skip.check_id == Checks.EMITTER_DIFFERENCE.check_id]
    assert len(emitter_skips) == 1 and "no flowing heating steps" in emitter_skips[0].reason


@pytest.mark.base
@pytest.mark.parametrize("is_layered", [False, True])
@pytest.mark.parametrize(
    "volume_in_liter, u_value_in_watt_per_m2_per_kelvin, is_found", [(80.0, 1.332, False), (80.0, 1.334, True), (500.0, 1.19, False), (500.0, 1.21, True)]
)
def test_a_small_buffer_may_lose_more_per_m2(
    volume_in_liter: float, u_value_in_watt_per_m2_per_kelvin: float, is_found: bool, is_layered: bool, tmp_path: Path
) -> None:
    """The limit is 1.333 W/(m² K) for a new tank of 80 l and 1.2 W/(m² K) for one of 500 l, in the mixed and in the layered buffer."""
    house = CleanHouse.build()
    Faults.config("heating-Buffer", "volume_heating_water_storage_in_liter", volume_in_liter)(house)
    Faults.config("heating-Buffer", "heat_transfer_coefficient_in_watt_per_m2_per_kelvin", u_value_in_watt_per_m2_per_kelvin)(house)
    if is_layered:
        house.realized["components"]["heating-Buffer"]["class"] = StratifiedHotWaterStorageConfig.MAIN_CLASS
    found = [(finding.check_id, finding.bead) for finding in audit(house, tmp_path / "house").findings]
    assert found == ([(Checks.BUFFER_U_VALUE.check_id, "")] if is_found else [])


@pytest.mark.base
def test_the_loss_of_a_layered_buffer_is_judged_like_that_of_a_mixed_one(tmp_path: Path) -> None:
    """Catches a layered buffer whose loss is too large, or differs between the KPIs and the energy balance, and is not found."""
    house = CleanHouse.build()
    Faults.entry("heating-Buffer", **{"class": StratifiedHotWaterStorage.__name__})(house)
    assert not audit(house, tmp_path / "clean").findings
    Faults.entry("Building", carriers={"space_heating_heat": {"consumption_kwh": 4000.0}})(house)
    Faults.kpi("Standby heat loss of Hot water storage", "heating-Buffer", 304.0)(house)
    assert {finding.check_id for finding in audit(house, tmp_path / "faulty").findings} == {Checks.BUFFER_LOSS_SHARE.check_id, Checks.BUFFER_LOSS.check_id}


@pytest.mark.base
@pytest.mark.parametrize("purpose", ["PerformanceFactorSpaceHeating", "PerformanceFactorHotWater"])
def test_each_monthly_factor_of_a_heat_pump_is_judged_by_itself(purpose: str, tmp_path: Path) -> None:
    """A month with heat but no factor and one with a factor of 0.5 are both named, though the other purpose is fine."""
    house = CleanHouse.build()
    house.monthly.loc[house.monthly.index[:2], f"{House.HEAT_PUMP} - {purpose} [Any - -]"] = [np.nan, 0.5]
    (finding,) = audit(house, tmp_path / "house").findings
    assert finding.check_id == Checks.COP_OF_MONTHLY_FILE.check_id
    below_one, without_value = finding.detail.split(";")
    assert f"2021-02 {purpose}" in below_one and f"2021-01 {purpose}" in without_value


@pytest.mark.base
def test_a_month_without_heat_for_the_rooms_needs_no_factor_for_them(tmp_path: Path) -> None:
    """In January the heat pump only charges hot water and defrosts with heat from the rooms' circuit."""
    house = CleanHouse.build()
    house.monthly.loc[house.monthly.index[0], f"{House.HEAT_PUMP} - PerformanceFactorSpaceHeating [Any - -]"] = np.nan
    january = house.results.index < "2021-02-01"
    house.results.loc[january, f"{House.HEAT_PUMP} - ThermalOutputPowerSH [Any - -]"] = -10.0
    findings = audit(house, tmp_path / "house").findings
    assert Checks.COP_OF_MONTHLY_FILE.check_id not in [finding.check_id for finding in findings]


@pytest.mark.base
def test_a_month_that_cools_more_than_it_heats_needs_a_factor_for_the_rooms(tmp_path: Path) -> None:
    """The cooling makes the heat of the rooms' circuit negative over January, but the rooms were heated too."""
    house = CleanHouse.build()
    house.monthly.loc[house.monthly.index[0], f"{House.HEAT_PUMP} - PerformanceFactorSpaceHeating [Any - -]"] = np.nan
    cools = (house.results.index < "2021-02-01") & (house.results.index.hour >= 13)
    house.results.loc[cools, f"{House.HEAT_PUMP} - ThermalOutputPowerSH [Any - -]"] = -6000.0
    house.results.loc[cools, f"{House.HEAT_PUMP} - ThermalPowerDrawnForCooling [Any - -]"] = 6000.0
    findings = audit(house, tmp_path / "house").findings
    (finding,) = [finding for finding in findings if finding.check_id == Checks.COP_OF_MONTHLY_FILE.check_id]
    assert "2021-01 PerformanceFactorSpaceHeating" in finding.detail


@pytest.mark.base
def test_there_is_a_fault_for_every_check() -> None:
    """Catches a new check without a test that shows it fail."""
    assert {fault.check for fault in Faults.all()} == set(Checks.all())


@pytest.mark.base
def test_a_run_without_a_file_skips_its_checks_with_the_reason(tmp_path: Path) -> None:
    """Catches a check that passes, or stops the audit, because the file it reads was never written."""
    house = CleanHouse.build().write(tmp_path / "house")
    for path in house.rglob("*"):
        if path.is_file() and path.name not in ("realized.simulation.yaml", "all_kpis.json"):
            path.unlink()
    log = AuditLog("house")
    run_checks(RunData.load(house), log)
    assert not log.findings
    of_the_kpis_alone = (Checks.KPIS_FINITE, Checks.EMS_GRID_IMPORT, Checks.KPI_SPELLING, Checks.KPI_NEGATIVE, Checks.HOT_WATER_UNMET, Checks.STARTS)
    assert set(log.passed()) == {check.check_id for check in of_the_kpis_alone}
    assert "balance_report.json" in next(entry.reason for entry in log.skipped if entry.check_id == Checks.BALANCE_VERDICT.check_id)
    assert log.family_status()[Family.ECONOMICS] == "SKIP"
    assert {entry.reason for entry in log.skipped if entry.family == Family.ECONOMICS} == {"the run wrote no lifecycle_costs.json"}


@pytest.mark.base
@pytest.mark.parametrize(
    "name, content, reason",
    [
        ("lifecycle_costs.json", "{}", "schema_version is None, this HiSim reads 1"),
        ("lifecycle_costs.json", '{"schema_version": 1, ', "lifecycle_costs.json is damaged"),
        ("cash_flow_timeline.csv", None, "No cash_flow_timeline.csv"),
        ("economic_inputs.json", None, "the run wrote no economic_inputs.json"),
    ],
    ids=["older version", "malformed json", "no cash flows", "no inputs"],
)
def test_costs_that_cannot_be_read_are_skipped_with_the_reason(tmp_path: Path, name: str, content: Optional[str], reason: str) -> None:
    """Catches an audit that stops at a run of an older HiSim, and a reason that names three files where one is missing."""
    house = CleanHouse.build().write(tmp_path / "house")
    if content is None:
        (house / name).unlink()
    else:
        (house / name).write_text(content, encoding="utf-8")
    log = AuditLog("house")
    run_checks(RunData.load(house), log)
    assert not log.findings
    reasons = {entry.reason for entry in log.skipped if entry.family == Family.ECONOMICS}
    assert len(reasons) == 1 and reason in reasons.pop()


@pytest.mark.base
def test_a_run_without_its_cash_flows_lacks_a_file(tmp_path: Path) -> None:
    """Catches a run whose costs nobody can read back and that nevertheless counts as complete."""
    house = CleanHouse.build().write(tmp_path / "house")
    before = runner.SimulationParametersFile.missing_files(house, with_lifecycle_costs=True)
    (house / "cash_flow_timeline.csv").unlink()
    assert "cash_flow_timeline.csv" not in before
    assert "cash_flow_timeline.csv" in runner.SimulationParametersFile.missing_files(house, with_lifecycle_costs=True)


class TestTheLossesOfTwoBatteries:
    """The losses of a second battery, 80 kWh and 20 kWh of standby, beside the first one's 150 and 50 kWh."""

    @staticmethod
    def house() -> House:
        """Return the sound house with a second battery in the same building."""
        house = CleanHouse.build()
        house.balance["components"].append(CleanHouse.balance_entry("SecondBattery", "Battery", 100.0, {}))
        for name, source, value in (
            ("Battery losses", "", 230.0), ("Battery losses", "SecondBattery", 80.0), ("Battery standby energy", "SecondBattery", 20.0),
        ):
            house.kpis[(name, source)] = {"tag": "Battery", "unit": "kWh", "value": value}
        return house

    @staticmethod
    def subjects(house: House, directory: Path) -> List[Tuple[str, str]]:
        """Return the check and the subject of every finding."""
        return [(finding.check_id, finding.subject) for finding in audit(house, directory).findings]

    @pytest.mark.base
    def test_each_is_compared_with_its_own_balance(self, tmp_path: Path) -> None:
        """Catches losses booked to the wrong one of two batteries, which leaves their total right."""
        house = self.house()
        assert not self.subjects(house, tmp_path / "sound")
        house.kpis[("Battery losses", "Battery")]["value"], house.kpis[("Battery losses", "SecondBattery")]["value"] = 80.0, 150.0
        check_id = Checks.BATTERY_LOSS.check_id
        assert self.subjects(house, tmp_path / "swapped") == [(check_id, "Battery"), (check_id, "SecondBattery")]

    @pytest.mark.base
    def test_a_battery_that_only_one_side_knows_is_a_finding(self, tmp_path: Path) -> None:
        """Catches a battery left out without a word: without a loss KPI, without a standby KPI, or without a balance."""
        for name in ("Battery losses", "Battery standby energy"):
            house = self.house()
            del house.kpis[(name, "SecondBattery")]
            assert (Checks.BATTERY_LOSS.check_id, "SecondBattery") in self.subjects(house, tmp_path / name)
        house = self.house()
        house.balance["components"].remove(house.entry("SecondBattery"))
        assert (Checks.BATTERY_LOSS.check_id, "SecondBattery") in self.subjects(house, tmp_path / "balance")

    @pytest.mark.base
    def test_a_building_without_a_total_is_a_finding(self, tmp_path: Path) -> None:
        """Catches the total of the building missing beside the losses of its batteries."""
        house = self.house()
        del house.kpis[("Battery losses", "")]
        assert self.subjects(house, tmp_path / "house") == [(Checks.BATTERY_LOSS.check_id, "all batteries of BUI1")]

    @pytest.mark.base
    def test_the_totals_of_two_buildings_are_not_added_up(self, tmp_path: Path) -> None:
        """Catches two buildings whose totals are swapped, 80 and 150 kWh, which leaves their sum right."""
        house = self.house()
        for name in ("Battery losses", "Battery standby energy"):
            house.second_building_kpis[(name, "SecondBattery")] = house.kpis.pop((name, "SecondBattery"))
        house.kpis[("Battery losses", "")]["value"] = 150.0
        house.second_building_kpis[("Battery losses", "")] = {"tag": "Battery", "unit": "kWh", "value": 80.0}
        assert not self.subjects(house, tmp_path / "sound")
        house.kpis[("Battery losses", "")]["value"], house.second_building_kpis[("Battery losses", "")]["value"] = 80.0, 150.0
        check_id = Checks.BATTERY_LOSS.check_id
        assert self.subjects(house, tmp_path / "swapped") == [(check_id, "all batteries of BUI1"), (check_id, "all batteries of BUI2")]


@pytest.mark.base
def test_a_house_without_heating_is_not_judged_cold(tmp_path: Path) -> None:
    """Catches the cold winter of a house that is only cooled, reported as a fault of its heating."""
    house = CleanHouse.build()
    house.entry("Building")["carriers"] = {}
    house.set_column("Building", "TemperatureIndoorAir", 10.0)
    log = audit(house, tmp_path / "house")
    assert not log.findings
    assert {Checks.INDOOR_MINIMUM.check_id, Checks.INDOOR_COLD_HOURS.check_id} <= {entry.check_id for entry in log.skipped}


@pytest.mark.base
@pytest.mark.parametrize("season, bead", [(0.0, RoomChecks.OUT_OF_SEASON_BEAD), (1.0, "")])
def test_a_cold_room_is_the_known_fault_only_outside_the_heating_season(season: float, bead: str, tmp_path: Path) -> None:
    """Catches a heating that is too weak in winter, reported as the known fault of the season's switch."""
    house = CleanHouse.build()
    house.results["HeatingCurveController - HeatingSeason [Any - -]"] = season
    Faults.column("Building", "TemperatureIndoorAir", 17.0, slice(0, 2))(house)
    assert [finding.bead for finding in audit(house, tmp_path / "house").findings] == [bead]


@pytest.mark.base
@pytest.mark.parametrize("kind", ["demo", "residential"])
def test_only_a_demo_may_leave_ports_unlinked(kind: str, tmp_path: Path) -> None:
    """Catches a real house with an open port that passes, and a demo without a building that fails for it."""
    house = CleanHouse.build()
    house.realized["setup_kind"] = kind
    house.balance["unlinked"] = [{"component": "Household", "output": "HeatingByDevices"}]
    assert [finding.check_id for finding in audit(house, tmp_path / "house").findings] == ([] if kind == "demo" else [Checks.UNLINKED.check_id])


@pytest.mark.base
def test_a_short_run_skips_the_bounds_per_year(tmp_path: Path) -> None:
    """Catches a smoke test that is judged by the hours, starts and costs of a whole year."""
    house = CleanHouse.build()
    house.results = house.results.iloc[:48]
    house.simulation["end_date"] = "2021-01-03T00:00:00"
    house.balance["timesteps"] = 48
    log = audit(house, tmp_path / "house")
    per_year = {
        Checks.INDOOR_COLD_HOURS, Checks.INDOOR_HOT_HOURS, Checks.EMITTER_ABOVE_DESIGN, Checks.HOT_WATER_SUPPLY_HOURS, Checks.STARTS,
        Checks.LIFECYCLE_REPORT_CHECKS, Checks.PLAUSIBILITY_RANGE,
    }
    assert not log.findings
    assert not {check.check_id for check in per_year} & set(log.passed())


@pytest.mark.base
def test_a_directory_without_results_is_refused(tmp_path: Path) -> None:
    """Catches a mistyped path that is reported as a run without a fault."""
    with pytest.raises(ValueError, match="no HiSim result directory"):
        RunData.load(tmp_path)


@pytest.mark.base
def test_a_check_that_says_nothing_stops_the_audit() -> None:
    """Catches a check that disappears from the report, which would look like a pass."""
    with pytest.raises(RuntimeError, match="balance_verdict"):
        AuditLog("house").require_every_check()


@pytest.mark.base
def test_the_house_moves_as_a_whole_and_keeps_its_household(tmp_path: Path) -> None:
    """Catches a stress scenario HiSim cannot load, one that changes nothing, and any change to the household.

    The household of the shipped file is computed; a scenario that took the stored one instead would audit another house.
    """
    for spec in runner.StressScenarios.all().values():
        directory = tmp_path / spec.scenario_id
        directory.mkdir()
        shipped = runner.repo_root() / spec.base_yaml_relpath
        path = runner.prepare_scenario_yaml(spec, directory)
        assert (path == shipped) == (spec.mutate_yaml is None)
        assert runner.check_lifecycle_cost_eligibility(path) is None
        before, after = (yaml.safe_load(file.read_text(encoding="utf-8")) for file in (shipped, path))
        assert after["components"]["Household"] == before["components"]["Household"]
        assert (after == before) == (spec.mutate_yaml is None)


@pytest.mark.base
def test_a_scenario_that_names_an_unknown_component_is_refused() -> None:
    """Catches a renamed component of a shipped file: its change would add a second component without a class."""
    with pytest.raises(KeyError, match="HeatDistributionController"):
        runner.StressScenarios.radiators_and_r32({"components": {}, "imports": {"heating": {}}})


@pytest.mark.base
def test_every_shipped_file_is_a_scenario_and_says_whether_it_has_costs() -> None:
    """Catches a shipped file the sweep misses, and one whose costs are left out without a reason."""
    specs = {spec.scenario_id: runner.repo_root() / spec.base_yaml_relpath for spec in runner.discover_shipped_scenarios()}
    assert set(specs.values()) == set((runner.repo_root() / "energy_systems").glob("*.energy_system.yaml"))
    reasons = {name: runner.check_lifecycle_cost_eligibility(path) for name, path in specs.items()}
    assert reasons["household_heatpump_building_sizer"] is None
    assert reasons["household_heatpump_car_building_sizer"] == "no cost facts for: Car, CarBattery"


@pytest.mark.base
def test_the_parameters_of_a_run_hold_period_country_and_options(tmp_path: Path) -> None:
    """Catches a Dutch run at German prices or in another year than its weather, and costs asked of a house without cost facts."""
    spec = runner.StressScenarios.all()["S4"]
    content = runner.SimulationParametersFile.content(spec, runner.RunOptions(tmp_path, days=2), with_lifecycle_costs=False)
    assert (content["start_date"], content["end_date"], content["country"]) == ("2019-01-01T00:00:00", "2019-01-03T00:00:00", "NL")
    assert not set(runner.SimulationParametersFile.LIFECYCLE_OPTIONS) & set(content["post_processing_options"])
    year = runner.SimulationParametersFile.content(spec, runner.RunOptions(tmp_path), with_lifecycle_costs=True)
    assert year["end_date"] == "2020-01-01T00:00:00"
    assert set(runner.SimulationParametersFile.LIFECYCLE_OPTIONS) <= set(year["post_processing_options"])
    assert "PLOT_SYSTEM_OVERVIEW" in year["post_processing_options"]


@pytest.mark.base
def test_an_overview_chart_that_failed_is_a_missing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a chart that failed and is only in the log; one left out for want of data is not missing."""

    def broken(_: OverviewChartContext) -> OverviewChartResult:
        raise ValueError("no such column")

    def without_data(_: OverviewChartContext) -> OverviewChartResult:
        return OverviewChartResult("without_data", "without_data", skipped_reason="no heat pump")

    lines: List[str] = []
    monkeypatch.setattr(hisim_log, "error", lines.append)
    monkeypatch.setattr(hisim_log, "information", lines.append)
    specs = (overview_runner.ChartSpec("broken", "broken", broken), overview_runner.ChartSpec("without_data", "without_data", without_data))
    monkeypatch.setattr(overview_runner, "CHART_REGISTRY", specs)
    before = runner.SimulationParametersFile.missing_files(tmp_path, with_lifecycle_costs=False)
    overview_runner.generate_overview_charts(OverviewChartContext(results=pd.DataFrame(), output_dir=tmp_path))
    (tmp_path / runner.SimulationParametersFile.LOG_FILE).write_text("\n".join(lines), encoding="utf-8")
    assert runner.SimulationParametersFile.missing_files(tmp_path, with_lifecycle_costs=False) == [*before, "the overview chart broken"]


class FakeRun:
    """Stands in for ``run_energy_system``: one crashes, the others write the sound house without a CSV file, one of them with an error at the end."""

    @staticmethod
    def run(energy_system_path: str, _parameters_path: str, result_directory: str, **_: Any) -> None:
        """Write a result directory, or fail like a simulation."""
        if "setup_two" in energy_system_path:
            raise ArithmeticError("does not\nconverge")
        house = CleanHouse.build().write(Path(result_directory))
        (house / "all_results.csv").unlink()
        if "cars" in energy_system_path:
            raise ValueError("no price for a device")


@pytest.mark.base
def test_a_failed_run_is_a_p0_finding_and_leaves_the_others_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a crash that ends the sweep without a report, a file the run forgot to write, and old results audited as new."""
    monkeypatch.setattr(runner, "run_energy_system", FakeRun.run)
    names = ("simple_system_setup_two", "simple_system_setup_one", "two_electric_cars")
    specs = [ScenarioSpec(name, name, "", f"energy_systems/{name}.energy_system.yaml") for name in names]
    options = runner.RunOptions(tmp_path)
    failed, incomplete, unpriced = runner.ScenarioRunner.run_all(specs, options)
    assert [(finding.check_id, finding.severity) for finding in failed.findings] == [("simulation_run_failed", Severity.P0)]
    assert "ArithmeticError: does not converge" in failed.findings[0].summary
    assert "all_results.csv" in next(finding.summary for finding in incomplete.findings if finding.check_id == "requested_files_missing")
    assert incomplete.family_status[Family.BALANCE].startswith("FAIL (1 P0")
    assert unpriced.findings[0].check_id == "simulation_run_failed" and Checks.BALANCE_VERDICT.check_id in unpriced.passed
    with pytest.raises(FileExistsError):
        runner.ScenarioRunner.run_all(specs, options)


def result_with(metrics: Dict[str, float], units: Optional[Dict[str, str]] = None) -> ScenarioAuditResult:
    """Return an audited run with some numbers and no finding."""
    return ScenarioAuditResult("house", "house", "house", metrics=metrics, metric_units=units or {}, family_status={family: "PASS" for family, _ in Family.TITLES})


@pytest.mark.base
def test_the_comparison_flags_five_percent_one_kelvin_and_what_was_zero() -> None:
    """Catches a change that is not flagged, an unchanged number that is, and a number that only one run has."""
    units = {"warm": "°C", "cold": "°C"}
    before = result_with({"small": 100.0, "large": 100.0, "zero": 0.0, "still": 0.0, "warm": 1.0, "cold": 1.0, "gone": 1.0}, units)
    after = result_with({"small": 104.0, "large": 94.0, "zero": 0.1, "still": 0.0, "warm": 1.9, "cold": -0.1, "fresh": 1.0}, units)
    BaselineComparison.attach([after], {"house": before})
    assert {delta.metric for delta in after.deltas if delta.flagged} == {"large", "zero", "cold"}
    assert "Only in the baseline (1): `gone`" in after.comparison_note and "Only in this run (1): `fresh`" in after.comparison_note


@pytest.mark.base
def test_the_findings_of_the_images_count_and_an_unjudged_image_is_one() -> None:
    """Catches a defect of an image that does not count, and an image the model could not judge that vanishes."""
    defect = {"severity": "p0", "category": "unit", "summary": "kW for W", "quoted_text": "17809 kW"}
    images = [
        {"image_path": "a.png", "verdict": "pass"},
        {"image_path": "b.png", "verdict": "fail", "findings": [defect]},
        {"image_path": "c.png", "verdict": "error", "error": "timeout"},
        {"image_path": "d.png", "verdict": "dry_run"},
    ]
    result = result_with({})
    ImageFindings.attach(result, {"images": images})
    assert [(finding.severity, finding.check_id) for finding in result.findings] == [("P0", "vlm_unit"), ("P1", "vlm_image_not_judged")]
    assert ImageFindings.pass_rate(result.vlm_report) == "1/4 (25%)"
    assert [entry.subject for entry in result.skipped] == ["d.png"]
    with pytest.raises(ValueError, match="severity"):
        ImageFindings.attach(result, {"images": [{"image_path": "d.png", "verdict": "fail", "findings": [{**defect, "severity": "high"}]}]})


@pytest.mark.base
def test_the_report_says_what_became_of_the_task_of_a_known_fault(tmp_path: Path) -> None:
    """Catches a fault that is back, reported as known because the closed task is still named."""
    house = CleanHouse.build()
    Faults.rename_kpi(house)
    result = plausibility_audit.audit_results_dir(house.write(tmp_path / "house"))
    bead = Checks.KPI_SPELLING.bead
    missing_list = BeadStatus.read(Path("no_such_folder") / "issues.jsonl")
    for statuses, text in (
        ({bead: "open"}, f"Known fault, task `{bead}`"),
        ({bead: "closed"}, "its fault is back"),
        ({}, "does not exist"),
        (missing_list, "the list of the tasks is missing"),
    ):
        assert text in MarkdownReport.render([result], statuses)


@pytest.mark.base
def test_the_command_line_audits_compares_and_fails_on_p0(tmp_path: Path) -> None:
    """Catches an exit code of 0 with a P0 finding, in the run itself or in its images, and a report without the comparison."""
    sound = CleanHouse.build().write(tmp_path / "sound" / "results")
    house = CleanHouse.build()
    Faults.kpi("Battery losses", "", 0.0)(house)
    broken = house.write(tmp_path / "broken" / "results")
    assert plausibility_audit.main(["--results-dir", str(sound)]) == 0
    assert plausibility_audit.main(["--results-dir", str(broken), "--compare-to", str(sound), "--out-dir", str(tmp_path / "out")]) == 1
    report = (tmp_path / "out" / "AUDIT_REPORT.md").read_text(encoding="utf-8")
    assert "**`[broken]` `battery_loss_mismatch`**" in report and "**New**" in report and "`kpi:Battery losses`" in report
    image = {"image_path": "a.png", "verdict": "fail", "findings": [{"severity": "P0", "summary": "kW for W"}]}
    (sound / ImageFindings.FILE_NAME).write_text(json.dumps({"images": [image]}), encoding="utf-8")
    assert plausibility_audit.main(["--results-dir", str(sound)]) == 1


@pytest.mark.base
def test_an_output_root_is_compared_scenario_by_scenario(tmp_path: Path) -> None:
    """Catches a sweep in which every scenario is compared with the same baseline."""
    house = CleanHouse.build()
    roots = tmp_path / "old", tmp_path / "new"
    for root in roots:
        house.write(root / "one" / "results")
    house.write(roots[1] / "two" / "results")
    results = [plausibility_audit.audit_results_dir(roots[1] / name / "results", scenario_id=name) for name in ("one", "two")]
    assert set(plausibility_audit.load_baselines(results, roots[0], None)) == {"one"}
    with pytest.raises(ValueError, match="none of the 2"):
        plausibility_audit.load_baselines(results, roots[1] / "one" / "results", None)


@pytest.mark.base
@pytest.mark.parametrize(
    "arguments",
    [
        ["--results-dir", "a", "b"],
        ["--results-dir", "a", "--days", "2"],
        ["--run", "--csv-dir", "a"],
        ["--run", "--vlm-report", "a"],
        ["--run", "--days", "0"],
        ["--results-dir", "a", "--compare-to", "nowhere"],
    ],
)
def test_options_that_do_not_fit_together_stop_before_a_run(arguments: List[str]) -> None:
    """Catches an option that is silently ignored, or refused only after an hour of simulations."""
    with pytest.raises(SystemExit) as stop:
        plausibility_audit.main(arguments)
    assert stop.value.code == 2


@pytest.mark.base
def test_stress_scenario_s5_builds_with_window_controller(tmp_path: Path) -> None:
    """S5 (cooling_summer) enables window opening with a wired WindowController so EF-31 does not refuse it."""
    from hisim.energy_system.executor import build_energy_system  # pylint: disable=import-outside-toplevel
    from hisim.simulationparameters import SimulationParameters  # pylint: disable=import-outside-toplevel

    spec = runner.StressScenarios.all()["S5"]
    es_path = runner.prepare_scenario_yaml(spec, tmp_path)
    es_path.write_text(es_path.read_text(encoding="utf-8").replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"), encoding="utf-8")
    built = build_energy_system(es_path, SimulationParameters.one_day_only(2021, 900))
    names = {name for name, _ in built.wired.components}
    assert {"Building", "WindowController"} <= names


@pytest.mark.base
def test_balance_audit_accepts_tiny_throughput_component_within_absolute_kwh_floor(tmp_path: Path) -> None:
    """A near-idle component closing under tolerance.absolute_kwh passes BalanceChecks even when residual_percent > 0.1 %."""
    house = CleanHouse.build()
    house.balance["tolerance"] = {"annual_relative": 0.001, "step_relative": 0.001, "absolute_kwh": 1e-6}
    pipe_entry = CleanHouse.balance_entry("Pipe", "HeatDistribution", 0.0, {})
    pipe_entry.update(residual_percent=97.0, residual_kwh=3.3e-12)
    house.balance["components"].append(pipe_entry)
    ok_result = plausibility_audit.audit_results_dir(house.write(tmp_path / "ok" / "results"), scenario_id="ok")
    assert not [f for f in ok_result.findings if f.check_id == Checks.COMPONENT_CLOSURE.check_id]

    house.balance["components"][-1]["residual_kwh"] = 1.1e-6
    bad_result = plausibility_audit.audit_results_dir(house.write(tmp_path / "bad" / "results"), scenario_id="bad")
    assert any(f.check_id == Checks.COMPONENT_CLOSURE.check_id and f.subject == "Pipe" for f in bad_result.findings)

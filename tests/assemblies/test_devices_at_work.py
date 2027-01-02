"""Devices that stand still on a day in January, run in their composed house on a day that needs them."""

from __future__ import annotations

import datetime
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

import pandas as pd
import pytest
import yaml

from hisim.components.air_conditioner.rating import TypicalSplitUnits
from hisim.components.lpg_household import LpgDataAcquisitionMode
from hisim.components.solar_thermal_system import SolarThermalSystem
from hisim.components.stratified_dhw_storage import StratifiedDHWStorage
from hisim.energy_system.executor import run_energy_system
from hisim.postprocessingoptions import PostProcessingOptions
from tests.assemblies.helpers import Real
from tests.assemblies.isolation import one_day

pytestmark = pytest.mark.assemblies


@dataclass(frozen=True)
class SolarCollectorBalance:
    """Energy-balance report summary for the solar-thermal collector component of one run."""

    overall_verdict: str
    component_verdict: str
    consumption_in_kwh: float
    residual_in_kwh: float
    solar_consumption_in_kwh: float
    solar_loss_in_kwh: float
    dhw_production_in_kwh: float
    dhw_stored_change_in_kwh: float
    electricity_consumption_in_kwh: float
    electricity_loss_in_kwh: float


class OneDay:
    """The results of a composed house on one day of 2021, in steps of 15 minutes."""

    SECONDS_PER_TIMESTEP: ClassVar[int] = 900
    #: Watt per kilowatt times time steps per hour: divides a sum over the steps into kilowatt hours.
    WATT_STEPS_PER_KILOWATT_HOUR: ClassVar[float] = 1000.0 * 3600 / SECONDS_PER_TIMESTEP
    #: Watt-hours per kilowatt-hour: divides a sum of per-step energies in Wh into kWh.
    WATT_HOURS_PER_KILOWATT_HOUR: ClassVar[float] = 1000.0

    def __init__(
        self,
        composed_file: str,
        day: str,
        directory: Path,
        parameters_by_import: Optional[Mapping[str, Mapping[str, Any]]] = None,
        *,
        predefined_profile: bool = False,
        post_processing_options: Sequence[str] = (),
    ) -> None:
        """Run the house from midnight to midnight.

        Args:
            composed_file: The house's file in ``energy_systems/``.
            day: The day, written as "2021-05-01".
            directory: Where the run writes.
            parameters_by_import: The assembly parameters that differ from the file, by the name of the import.
            predefined_profile: When True, switch the household occupancy to the bundled predefined profile so the run
                needs no LoadProfileGenerator service or cache.
            post_processing_options: Post-processing option names to pass to the simulation parameters.
        """
        document: Dict[str, Any] = yaml.safe_load((Real.ENERGY_SYSTEMS / composed_file).read_text(encoding="utf-8"))
        if predefined_profile:
            document["components"]["Household"]["config"]["data_acquisition_mode"] = LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE.name
        for name, assembly_parameters in (parameters_by_import or {}).items():
            document["imports"][name]["parameters"] = {**document["imports"][name].get("parameters", {}), **assembly_parameters}
        house = directory / composed_file
        house.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        parameters: Dict[str, Any] = {
            **one_day(datetime.date.fromisoformat(day)),
            "seconds_per_timestep": self.SECONDS_PER_TIMESTEP, "logging_level": 3, "post_processing_options": list(post_processing_options),
        }
        path = directory / "one_day.simulation.yaml"
        path.write_text(yaml.safe_dump(parameters), encoding="utf-8")
        self.results_directory: Path = directory / "results"
        built = run_energy_system(house, path, result_directory=str(self.results_directory))
        self.results: pd.DataFrame = built.simulator.results_data_frame

    def series(self, component: str, output: str) -> "pd.Series[float]":
        """Return one output of one component; the column is named "component - output [load type - unit]"."""
        columns: List[str] = [column for column in self.results.columns if column.startswith(f"{component} - {output} [")]
        assert len(columns) == 1, f"{component} has {len(columns)} outputs {output}"
        return self.results[columns[0]]

    def energy_in_kilowatt_hour(self, component: str, power_output: str) -> float:
        """Return the energy of an output in watt over the day."""
        return float(self.series(component, power_output).sum()) / self.WATT_STEPS_PER_KILOWATT_HOUR

    def energy_from_watt_hour_in_kwh(self, component: str, energy_output: str) -> float:
        """Return the summed energy of an output recorded in watt-hours per step, in kWh."""
        return float(self.series(component, energy_output).sum()) / self.WATT_HOURS_PER_KILOWATT_HOUR

    def solar_collector_balance(self, component: str) -> SolarCollectorBalance:
        """Read the exported energy-balance summary for a solar-thermal collector component, in kWh."""
        report = json.loads((self.results_directory / "balance_report.json").read_text(encoding="utf-8"))
        entries = {entry["component"]: entry for entry in report["components"]}
        entry = entries[component]
        carriers = entry["carriers"]
        solar = carriers.get("solar", {})
        dhw = carriers.get("domestic_hot_water_heat", {})
        electricity = carriers.get("electricity", {})
        return SolarCollectorBalance(
            overall_verdict=str(report["verdict"]),
            component_verdict=str(entry["verdict"]),
            consumption_in_kwh=float(entry["consumption_kwh"]),
            residual_in_kwh=float(entry["residual_kwh"]),
            solar_consumption_in_kwh=float(solar.get("consumption_kwh", 0.0)),
            solar_loss_in_kwh=float(solar.get("loss_kwh", 0.0)),
            dhw_production_in_kwh=float(dhw.get("production_kwh", 0.0)),
            dhw_stored_change_in_kwh=float(dhw.get("stored_change_kwh", 0.0)),
            electricity_consumption_in_kwh=float(electricity.get("consumption_kwh", 0.0)),
            electricity_loss_in_kwh=float(electricity.get("loss_kwh", 0.0)),
        )


class SolarThermalCollection:
    """Shared constants and balance checks for sunny-day solar-thermal assembly runs."""

    GAS_COMPOSED_FILE: ClassVar[str] = "household_gas_solar_thermal_building_sizer.composed.energy_system.yaml"
    HEATPUMP_COMPOSED_FILE: ClassVar[str] = "household_heatpump_solar_thermal_building_sizer.composed.energy_system.yaml"
    SOLAR_IMPORT: ClassVar[str] = "solar"
    COLLECTOR_COMPONENT: ClassVar[str] = "solar-Collector"
    CYLINDER_COMPONENT: ClassVar[str] = "dhw-DHWStorage"
    SUNNY_DAY: ClassVar[str] = "2021-07-05"
    WINTER_TEST_DAY: ClassVar[str] = "2021-01-01"
    #: Areas that do not fill the cylinder by the evening of the sunny day; from 4 m² on the 80 °C stop ends the charge early.
    AREA_SWEEP_IN_M2: ClassVar[Tuple[float, ...]] = (1.0, 2.0, 3.0)
    MINIMUM_AREA_IN_M2: ClassVar[float] = 0.01
    NORTH_VERTICAL_AZIMUTH_IN_DEGREE: ClassVar[float] = 0.0
    NORTH_VERTICAL_TILT_IN_DEGREE: ClassVar[float] = 90.0
    #: Relative tolerance for balance closure and sender/receiver heat agreement (simulator convergence bound).
    CONVERGENCE_RELATIVE_TOLERANCE: ClassVar[float] = 1e-6

    @classmethod
    def run_day(
        cls,
        directory: Path,
        *,
        composed_file: str = GAS_COMPOSED_FILE,
        day: str = SUNNY_DAY,
        solar_parameters: Optional[Mapping[str, float]] = None,
    ) -> OneDay:
        """Run one composed solar-thermal house for a day with the bundled predefined household and balance export."""
        parameters_by_import = {cls.SOLAR_IMPORT: solar_parameters} if solar_parameters is not None else None
        return OneDay(
            composed_file,
            day,
            directory,
            parameters_by_import,
            predefined_profile=True,
            post_processing_options=(PostProcessingOptions.EXPORT_ENERGY_BALANCE.name,),
        )

    @classmethod
    def assert_collector_balance_closes(cls, day: OneDay, delivered_heat_in_kwh: float) -> SolarCollectorBalance:
        """Assert that the run and the solar collector close their energy balances and agree with the DHW cylinder."""
        balance = day.solar_collector_balance(cls.COLLECTOR_COMPONENT)
        assert balance.overall_verdict == "closes"
        assert balance.component_verdict == "closes"
        assert abs(balance.residual_in_kwh) <= cls.CONVERGENCE_RELATIVE_TOLERANCE * max(balance.consumption_in_kwh, 1.0)
        cylinder_received_in_kwh = day.energy_from_watt_hour_in_kwh(
            cls.CYLINDER_COMPONENT, StratifiedDHWStorage.ThermalEnergyFromSecondaryHeatGenerator
        )
        # Sender (collector) and receiver (cylinder secondary coil) book the same fluid-loop heat up to step convergence.
        assert balance.dhw_production_in_kwh == pytest.approx(
            delivered_heat_in_kwh, rel=cls.CONVERGENCE_RELATIVE_TOLERANCE, abs=1e-6
        )
        assert cylinder_received_in_kwh == pytest.approx(
            delivered_heat_in_kwh, rel=cls.CONVERGENCE_RELATIVE_TOLERANCE, abs=1e-6
        )
        assert balance.solar_consumption_in_kwh == pytest.approx(
            balance.dhw_production_in_kwh + balance.solar_loss_in_kwh + balance.dhw_stored_change_in_kwh,
            rel=cls.CONVERGENCE_RELATIVE_TOLERANCE,
            abs=1e-6,
        )
        assert balance.electricity_loss_in_kwh == pytest.approx(
            balance.electricity_consumption_in_kwh, rel=cls.CONVERGENCE_RELATIVE_TOLERANCE, abs=1e-9
        )
        return balance


@pytest.fixture(scope="module", name="gas_solar_default_july_day")
def _gas_solar_default_july_day(tmp_path_factory: pytest.TempPathFactory) -> OneDay:
    """Run the default composed gas + solar-thermal house once on 5 July for tests that read its baseline."""
    directory = tmp_path_factory.mktemp("gas_solar_july_default")
    return SolarThermalCollection.run_day(directory)


def test_the_electric_car_charges_on_the_surplus_of_a_day_in_may(tmp_path: Path) -> None:
    """The parked car takes 16 kWh of the solar surplus, never more than it is offered, and is full in the evening."""
    day = OneDay("household_heatpump_car_building_sizer.composed.energy_system.yaml", "2021-05-01", tmp_path)

    offered = day.series("control-EMS", "DispatchTocar_L1EVChargeControl_ElectricityTargetFromEMS")
    charged = day.series("car-CarBattery", "AcBatteryChargingPower")
    assert day.energy_in_kilowatt_hour("car-CarBattery", "AcBatteryChargingPower") == pytest.approx(16.3, abs=1.0)
    assert (charged <= offered.clip(lower=0.0) + 1.0).all()
    assert day.series("car-CarBattery", "StateOfCharge").iloc[-1] > 0.9


def test_an_air_conditioner_that_only_runs_at_full_power_draws_more_electricity_on_a_warm_day_in_july(tmp_path: Path) -> None:
    """A unit that can go down to 70 % of its power cools the same with less electricity than one that cannot.

    Catches the smallest power share of the assembly not reaching the unit. The sweep of its contract cannot, since the
    heat drawn from the rooms does not depend on that share.

    The typical unit of this size is 5.9 % more efficient at its smallest power than at full power. One that always ran at
    its smallest power would save all of that, one that always ran at full power nothing. This house needs both in turn:
    it saves 2.0 % (3.93 instead of 4.01 kWh).
    """
    advantage_at_smallest_power = TypicalSplitUnits.COOLING_EFFICIENCY_RATIO_AT_MINIMUM_POWER[0].median
    unit = "air_conditioning-AirConditioner"
    drawn, electricity = [], []
    for minimum_power_share in (0.7, 1.0):
        directory = tmp_path / str(minimum_power_share)
        directory.mkdir()
        day = OneDay(
            "air_conditioner_household_building_sizer.composed.energy_system.yaml", "2021-07-05", directory,
            {
                "air_conditioning": {
                    "cooling_points": [{"outdoor_temperature_in_celsius": 35.0, "capacity_in_watt": 2000.0, "efficiency": 4.099}],
                    "minimum_cooling_power_share": minimum_power_share,
                }
            },
        )
        drawn.append(day.energy_in_kilowatt_hour(unit, "HeatDrawnForCoolingInWatt"))
        electricity.append(day.energy_in_kilowatt_hour(unit, "ElectricalPowerConsumption"))

    assert drawn[1] == pytest.approx(drawn[0], rel=1e-6)
    assert 1.01 < electricity[1] / electricity[0] < advantage_at_smallest_power


def test_the_air_conditioner_cools_the_house_on_a_warm_day_in_july(tmp_path: Path) -> None:
    """The unit draws 20 kWh of heat from the house, sun on walls and roof included, and holds the room near 25 °C; without it the room gets warmer than 28 °C."""
    day = OneDay("air_conditioner_household_building_sizer.composed.energy_system.yaml", "2021-07-05", tmp_path)

    unit = "air_conditioning-AirConditioner"
    assert day.energy_in_kilowatt_hour(unit, "HeatDrawnForCoolingInWatt") == pytest.approx(20.2, abs=2.0)
    assert day.energy_in_kilowatt_hour(unit, "ElectricalPowerConsumption") == pytest.approx(4.0, abs=0.6)
    assert day.series("Building", "TemperatureIndoorAir").max() < 26.5


def test_the_air_conditioner_heats_the_house_on_the_coldest_day_of_the_year(tmp_path: Path) -> None:
    """At -4 °C on average and -6.7 °C in the morning the unit keeps the room at 20 °C.

    Independent order-of-magnitude check: the 7727 W / 27 K (= 286 W/K) design house at -4 °C mean outdoors
    (ΔT = 24 K over 24 h) loses ~165 kWh gross; subtracting thermal mass damping from the preceding warmer days plus
    internal/solar gains leaves ~85 kWh net heating. At -4 °C outdoors (Carnot-scaled from the 7 °C rated COP of 3.56
    with part-load bonus) the daily COP lies in (2.0, 4.5).

    Catches a house whose unit only cools, which is at 7 °C at the end of this day, and a unit too small for the house.
    """
    day = OneDay("air_conditioner_household_building_sizer.composed.energy_system.yaml", "2021-01-03", tmp_path)

    unit = "air_conditioning-AirConditioner"
    heat_in_kwh = day.energy_in_kilowatt_hour(unit, "HeatDeliveredInWatt")
    assert heat_in_kwh == pytest.approx(85.0, abs=8.0)
    assert 2.0 < heat_in_kwh / day.energy_in_kilowatt_hour(unit, "ElectricalPowerConsumption") < 4.5
    assert day.energy_in_kilowatt_hour(unit, "HeatDrawnForCoolingInWatt") == 0.0
    assert day.series("Building", "TemperatureIndoorAir").min() > 19.0


def test_a_more_efficient_air_conditioner_draws_less_electricity_on_a_warm_day_in_july(tmp_path: Path) -> None:
    """Twice the rated efficiency halves the electricity for the same cooling.

    The contract of the assembly cannot test this: it sweeps numbers, and the efficiency stands in a list of rating points.
    """
    unit = "air_conditioning-AirConditioner"
    drawn, electricity = [], []
    for efficiency in (3.75, 7.5):
        directory = tmp_path / str(efficiency)
        directory.mkdir()
        day = OneDay(
            "air_conditioner_household_building_sizer.composed.energy_system.yaml", "2021-07-05", directory,
            {"air_conditioning": {"cooling_points": [{"outdoor_temperature_in_celsius": 35.0, "capacity_in_watt": 2000.0, "efficiency": efficiency}]}},
        )
        drawn.append(day.energy_in_kilowatt_hour(unit, "HeatDrawnForCoolingInWatt"))
        electricity.append(day.energy_in_kilowatt_hour(unit, "ElectricalPowerConsumption"))

    assert drawn[0] > 10.0, "the unit has to run for the comparison to say anything"
    assert drawn[1] == pytest.approx(drawn[0], rel=1e-6)
    assert electricity[1] == pytest.approx(electricity[0] / 2, rel=1e-6)


@pytest.mark.parametrize(
    ("composed_file", "expected_heat_in_kwh"),
    [
        (SolarThermalCollection.GAS_COMPOSED_FILE, 11.6),
        (SolarThermalCollection.HEATPUMP_COMPOSED_FILE, 9.9),
    ],
)
def test_the_solar_thermal_collector_charges_the_cylinder_on_a_sunny_day_in_july(
    composed_file: str,
    expected_heat_in_kwh: float,
    gas_solar_default_july_day: OneDay,
    tmp_path: Path,
) -> None:
    """Catches a broken solar-thermal assembly whose pump never starts or fails to heat the cylinder in summer.

    The assembly's own contract runs on a day in March without a house. On 5 July in
    Aachen the default 4 m² collector starts its pump, circulates fluid through the DHW cylinder's secondary coil,
    warms the cylinder to the 80 °C stop but not beyond it, and closes its energy balance in both composed houses.
    """
    day = (
        gas_solar_default_july_day
        if composed_file == SolarThermalCollection.GAS_COMPOSED_FILE
        else SolarThermalCollection.run_day(tmp_path, composed_file=composed_file)
    )
    collector = SolarThermalCollection.COLLECTOR_COMPONENT

    delivered_heat_in_kwh = day.energy_in_kilowatt_hour(collector, SolarThermalSystem.ThermalPowerOutput)
    pump_electricity_in_kwh = day.energy_in_kilowatt_hour(collector, SolarThermalSystem.ElectricityConsumptionOutput)
    operating_time_in_seconds = float(day.series(collector, SolarThermalSystem.OperatingTimeInSeconds).sum())
    pump_starts = float(day.series(collector, SolarThermalSystem.NumberOfStarts).sum())
    peak_mass_flow_in_kg_per_second = float(day.series(collector, SolarThermalSystem.WaterMassFlowOutput).max())
    peak_lower_sensor_temperature_in_celsius = float(
        day.series(SolarThermalCollection.CYLINDER_COMPONENT, StratifiedDHWStorage.LowerSensorWaterTemperatureAtEndOfStepInCelsius).max()
    )

    # 1.5 kWh band around measured 11.63 kWh (gas) / 9.91 kWh (heat pump) catches major physics regressions without snapping on minor profile edits.
    assert delivered_heat_in_kwh == pytest.approx(expected_heat_in_kwh, abs=1.5)
    assert pump_starts >= 1.0
    assert operating_time_in_seconds > 18_000.0
    assert peak_mass_flow_in_kg_per_second > 0.01
    assert pump_electricity_in_kwh > 0.0
    assert peak_lower_sensor_temperature_in_celsius > 75.0
    upper_sensor_in_celsius = day.series(SolarThermalCollection.CYLINDER_COMPONENT, StratifiedDHWStorage.WaterTemperatureAtEndOfStepInCelsius)
    assert upper_sensor_in_celsius.max() == pytest.approx(80.0, abs=0.5)
    SolarThermalCollection.assert_collector_balance_closes(day, delivered_heat_in_kwh)


def test_a_larger_solar_collector_delivers_more_heat_on_a_sunny_day_in_july(tmp_path: Path) -> None:
    """Catches wrong-sign or disconnected collector-area sizing on a sunny July day where the pump actually runs.

    Sweeps ``area_in_m2`` across 1, 2, and 3 m² in the composed gas + solar-thermal house. Incident solar energy must
    scale linearly with area, delivered heat and peak collector mass flow must strictly increase, the pump must run at
    every size, and each run's collector energy balance must close.
    """
    collector = SolarThermalCollection.COLLECTOR_COMPONENT
    incident_solar_in_kwh: List[float] = []
    delivered_heat_in_kwh_by_area: List[float] = []
    peak_mass_flow_in_kg_per_second_by_area: List[float] = []

    for area_in_m2 in SolarThermalCollection.AREA_SWEEP_IN_M2:
        directory = tmp_path / f"area_{area_in_m2:g}"
        directory.mkdir()
        day = SolarThermalCollection.run_day(directory, solar_parameters={"area_in_m2": area_in_m2})

        delivered_heat_in_kwh = day.energy_in_kilowatt_hour(collector, SolarThermalSystem.ThermalPowerOutput)
        solar_in_kwh = day.energy_in_kilowatt_hour(collector, SolarThermalSystem.SolarPowerOnCollector)
        operating_time_in_seconds = float(day.series(collector, SolarThermalSystem.OperatingTimeInSeconds).sum())
        pump_starts = float(day.series(collector, SolarThermalSystem.NumberOfStarts).sum())
        peak_mass_flow_in_kg_per_second = float(day.series(collector, SolarThermalSystem.WaterMassFlowOutput).max())

        assert delivered_heat_in_kwh > 4.0
        assert pump_starts >= 1.0
        assert operating_time_in_seconds > 3600.0
        assert peak_mass_flow_in_kg_per_second > 0.0
        SolarThermalCollection.assert_collector_balance_closes(day, delivered_heat_in_kwh)

        incident_solar_in_kwh.append(solar_in_kwh)
        delivered_heat_in_kwh_by_area.append(delivered_heat_in_kwh)
        peak_mass_flow_in_kg_per_second_by_area.append(peak_mass_flow_in_kg_per_second)

    # Same plane orientation and weather on every run, so incident solar energy scales directly with aperture area.
    area_small_in_m2, area_mid_in_m2, area_large_in_m2 = SolarThermalCollection.AREA_SWEEP_IN_M2
    assert incident_solar_in_kwh[1] == pytest.approx(
        incident_solar_in_kwh[0] * (area_mid_in_m2 / area_small_in_m2), rel=SolarThermalCollection.CONVERGENCE_RELATIVE_TOLERANCE
    )
    assert incident_solar_in_kwh[2] == pytest.approx(
        incident_solar_in_kwh[0] * (area_large_in_m2 / area_small_in_m2), rel=SolarThermalCollection.CONVERGENCE_RELATIVE_TOLERANCE
    )
    assert delivered_heat_in_kwh_by_area[0] < delivered_heat_in_kwh_by_area[1] < delivered_heat_in_kwh_by_area[2]
    assert peak_mass_flow_in_kg_per_second_by_area[0] < peak_mass_flow_in_kg_per_second_by_area[1] < peak_mass_flow_in_kg_per_second_by_area[2]


def test_reducing_irradiance_or_area_reduces_solar_thermal_heat_delivered(
    gas_solar_default_july_day: OneDay,
    tmp_path: Path,
) -> None:
    """Catches a vacuous collection test by confirming lower plane irradiance or smaller area reduces heat delivered.

    Compares the default 4 m² south-facing collector on 5 July against a north-facing vertical collector (lower
    plane-of-array irradiance), the minimum 0.01 m² collector area, and a winter day (1 January, where
    plane irradiance stays too low for the solar pump to start).
    """
    collector = SolarThermalCollection.COLLECTOR_COMPONENT
    baseline_incident_in_kwh = gas_solar_default_july_day.energy_in_kilowatt_hour(collector, SolarThermalSystem.SolarPowerOnCollector)
    baseline_delivered_in_kwh = gas_solar_default_july_day.energy_in_kilowatt_hour(collector, SolarThermalSystem.ThermalPowerOutput)
    assert baseline_delivered_in_kwh > 10.0

    north_directory = tmp_path / "north_vertical"
    north_directory.mkdir()
    north_day = SolarThermalCollection.run_day(
        north_directory,
        solar_parameters={
            "azimuth_in_degree": SolarThermalCollection.NORTH_VERTICAL_AZIMUTH_IN_DEGREE,
            "tilt_in_degree": SolarThermalCollection.NORTH_VERTICAL_TILT_IN_DEGREE,
        },
    )
    north_incident_in_kwh = north_day.energy_in_kilowatt_hour(collector, SolarThermalSystem.SolarPowerOnCollector)
    north_delivered_in_kwh = north_day.energy_in_kilowatt_hour(collector, SolarThermalSystem.ThermalPowerOutput)
    assert north_incident_in_kwh < 0.35 * baseline_incident_in_kwh
    assert north_delivered_in_kwh < 0.5 * baseline_delivered_in_kwh
    SolarThermalCollection.assert_collector_balance_closes(north_day, north_delivered_in_kwh)

    tiny_directory = tmp_path / "minimum_area"
    tiny_directory.mkdir()
    tiny_day = SolarThermalCollection.run_day(
        tiny_directory, solar_parameters={"area_in_m2": SolarThermalCollection.MINIMUM_AREA_IN_M2}
    )
    tiny_delivered_in_kwh = tiny_day.energy_in_kilowatt_hour(collector, SolarThermalSystem.ThermalPowerOutput)
    assert 0.0 < tiny_delivered_in_kwh < 0.5
    SolarThermalCollection.assert_collector_balance_closes(tiny_day, tiny_delivered_in_kwh)

    winter_directory = tmp_path / "winter_day"
    winter_directory.mkdir()
    winter_day = SolarThermalCollection.run_day(winter_directory, day=SolarThermalCollection.WINTER_TEST_DAY)
    winter_delivered_in_kwh = winter_day.energy_in_kilowatt_hour(collector, SolarThermalSystem.ThermalPowerOutput)
    assert winter_delivered_in_kwh == 0.0
    assert float(winter_day.series(collector, SolarThermalSystem.OperatingTimeInSeconds).sum()) == 0.0
    assert float(winter_day.series(collector, SolarThermalSystem.NumberOfStarts).sum()) == 0.0
    assert float(winter_day.series(collector, SolarThermalSystem.WaterMassFlowOutput).max()) == 0.0
    SolarThermalCollection.assert_collector_balance_closes(winter_day, winter_delivered_in_kwh)

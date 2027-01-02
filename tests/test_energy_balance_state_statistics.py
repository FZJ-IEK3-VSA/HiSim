"""Tests for StatisticTag, StateStatistics and the statistics of the tagged outputs in balance_report.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd
import pytest
import yaml

from hisim import component as cp, loadtypes as lt
from hisim.components.advanced_battery_bslib import Battery, BatteryConfig
from hisim.components.advanced_ev_battery_bslib import CarBattery, CarBatteryConfig
from hisim.components.generic_boiler import GenericBoiler, GenericBoilerConfig
from hisim.components.generic_district_heating import DistrictHeating, DistrictHeatingConfig
from hisim.components.generic_electric_heating import ElectricHeating, ElectricHeatingConfig
from hisim.components.generic_pv_system import PVLibModuleAndInverterEnum, PVSystem, PVSystemConfig
from hisim.components.more_advanced_heat_pump import MoreAdvancedHeatPumpHPLib, PositionHotWaterStorageInSystemSetup
from hisim.components.simple_water_storage import SimpleDHWStorage, SimpleHotWaterStorage
from hisim.config import ComponentID
from hisim.contracts.energy_ports import EnergyPort, StatisticTag
from hisim.energy_system.executor import run_energy_system
from hisim.postprocessing.energy_balance.export import EnergyBalanceReport
from hisim.postprocessing.energy_balance.statistics import StateStatistics
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.test_heat_pump_flow_booking import SingleStep


class TaggedRun:
    """Builds a balance report from a few tagged outputs and their columns, and the components whose tags are read."""

    PARAMETERS = SimulationParameters.one_day_only(2021, 900)

    @staticmethod
    def output(component: str, field: str, unit: lt.Units, statistic: StatisticTag) -> cp.ComponentOutput:
        """Return an output without an energy port that carries a statistic tag."""
        return cp.ComponentOutput(component, field, lt.LoadTypes.ANY, unit, component_id=ComponentID(component), statistic=statistic)

    @staticmethod
    def statistics(outputs: Sequence[cp.ComponentOutput], columns: List[List[float]], seconds_per_timestep: float = 3600.0) -> Dict[str, Any]:
        """Return ``states`` and ``site`` of a run with the outputs' columns, its steps 12 h apart from 2021-01-01."""
        table = pd.DataFrame(np.array(columns).T, index=pd.date_range("2021-01-01", periods=len(columns[0]), freq="12h"))
        return EnergyBalanceReport(table, outputs, [], seconds_per_timestep=seconds_per_timestep).state_and_site_statistics()

    @staticmethod
    def tags(component: cp.Component) -> Dict[str, StatisticTag]:
        """Return the statistic tags of a component's outputs, by the output's name."""
        return {output.field_name: output.statistic for output in component.outputs if output.statistic is not None}

    @classmethod
    def array(cls, power_in_watt: float, module_name: Optional[str] = None, database: Optional[PVLibModuleAndInverterEnum] = None) -> PVSystem:
        """Return a PV array of the given power and module, the preset's module when none is named."""
        config = PVSystemConfig.preset_rooftop("PVSystem")
        config.power_in_watt = power_in_watt
        config.installation_location = lt.InstallationLocation.OUTDOORS
        if module_name is not None and database is not None:
            config.module_name, config.module_database = module_name, database
        array: PVSystem = PVSystem(cls.PARAMETERS, config)
        return array

    @classmethod
    def substation(cls, connected_load_in_watt: float) -> DistrictHeating:
        """Return a district-heating substation with hot water and the given connected load."""
        config = DistrictHeatingConfig.preset_standard("DistrictHeating")
        config.with_domestic_hot_water_preparation = True
        config.connected_load_in_w = connected_load_in_watt
        return DistrictHeating(cls.PARAMETERS, config)


@pytest.mark.base
def test_statistic_tag_refuses_invalid_metadata() -> None:
    """StatisticTag refuses a missing, a foreign and an impossible number, and a role that is none."""
    with pytest.raises(ValueError, match="requires rated_in_watt"):
        StatisticTag(lt.StatisticRole.THERMAL_OUTPUT_POWER)
    with pytest.raises(ValueError, match="requires capacity_in_kilowatt_hour"):
        StatisticTag(lt.StatisticRole.STATE_OF_CHARGE)
    with pytest.raises(ValueError, match="does not accept module_area_in_square_metre"):
        StatisticTag(lt.StatisticRole.THERMAL_OUTPUT_POWER, rated_in_watt=5000.0, module_area_in_square_metre=10.0)
    with pytest.raises(ValueError, match="must be finite and > 0"):
        StatisticTag(lt.StatisticRole.ELECTRIC_OUTPUT_POWER, rated_in_watt=0.0)
    with pytest.raises(ValueError, match="does not accept rated_in_watt"):
        StatisticTag(lt.StatisticRole.OCCUPANTS, rated_in_watt=1.0)
    with pytest.raises(ValueError, match="does not accept capacity_in_kilowatt_hour"):
        StatisticTag(lt.StatisticRole.STORAGE_TEMPERATURE, capacity_in_kilowatt_hour=1.0)
    with pytest.raises(ValueError, match="must be a StatisticRole"):
        StatisticTag("occupants")  # type: ignore[arg-type]
    for impossible in (0.0, -5.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="capacity_in_kilowatt_hour must be finite and > 0"):
            StatisticTag(lt.StatisticRole.STATE_OF_CHARGE, capacity_in_kilowatt_hour=impossible)
        with pytest.raises(ValueError, match="module_area_in_square_metre must be finite and > 0"):
            StatisticTag(lt.StatisticRole.ELECTRIC_OUTPUT_POWER, rated_in_watt=1.0, module_area_in_square_metre=impossible)


@pytest.mark.base
@pytest.mark.parametrize("role", list(lt.StatisticRole))
def test_every_role_refuses_an_output_of_a_foreign_unit(role: lt.StatisticRole) -> None:
    """A power role refuses °C, a temperature role W, and the other roles refuse both, with the output's name in the message."""
    numbers = {
        lt.StatisticRole.THERMAL_OUTPUT_POWER: {"rated_in_watt": 10000.0},
        lt.StatisticRole.ELECTRIC_OUTPUT_POWER: {"rated_in_watt": 10000.0},
        lt.StatisticRole.STATE_OF_CHARGE: {"capacity_in_kilowatt_hour": 10.0},
    }
    tag = StatisticTag(role, **numbers.get(role, {}))
    is_power, is_temperature = role.value.endswith("_power"), role.value.endswith("_temperature")
    for unit, fits in ((lt.Units.WATT, is_power), (lt.Units.CELSIUS, is_temperature)):
        if fits:
            assert TaggedRun.output("Device", "Value", unit, tag).statistic is tag
            continue
        with pytest.raises(ValueError, match=r"on Device\.Value does not fit unit"):
            TaggedRun.output("Device", "Value", unit, tag)


@pytest.mark.base
def test_state_statistics_pure_functions_on_hand_built_arrays() -> None:
    """Every static function of StateStatistics produces exact values on hand-built arrays."""
    idx = pd.date_range("2021-01-01", periods=8, freq="6h")
    outdoor = np.array([4.0, 2.0, 0.0, 2.0, -6.0, -8.0, -4.0, -6.0])
    out_stats = StateStatistics.outdoor_air_temperature(outdoor, index=idx)
    assert out_stats["coldest_day"] == "2021-01-02"
    assert out_stats["coldest_day_mean_in_celsius"] == pytest.approx(-6.0)
    assert StateStatistics.coldest_day(outdoor, idx.tz_localize("Europe/Berlin")) == ("2021-01-02", pytest.approx(-6.0))
    assert StateStatistics.coldest_day(np.array([]), idx[:0]) == (None, None)

    # Thermal output power: 4 active steps (1.0 W is not above the threshold), 900 s each => 1.0 h runtime; the sum of
    # the heat is 12001 W * 0.25 h over 4000 W. The last step cools and counts nowhere.
    th = np.array([0.0, 1.0, 2000.0, 4000.0, 0.0, 3000.0, 3000.0, -9000.0])
    th_stats = StateStatistics.thermal_output_power(
        th,
        rated_in_watt=4000.0,
        seconds_per_timestep=900.0,
        index=idx,
        coldest_day=out_stats["coldest_day"],
        coldest_day_mean_outdoor_in_celsius=out_stats["coldest_day_mean_in_celsius"],
    )
    assert th_stats["runtime_hours"] == pytest.approx(1.0)
    assert th_stats["full_load_hours"] == pytest.approx(12001.0 * 0.25 / 4000.0)
    assert th_stats["peak_in_watt"] == pytest.approx(4000.0)
    assert th_stats["peak_on_coldest_day_in_watt"] == pytest.approx(3000.0)
    assert th_stats["coldest_day"] == "2021-01-02"
    assert th_stats["coldest_day_mean_outdoor_in_celsius"] == pytest.approx(-6.0)
    assert th_stats["rated_in_watt"] == pytest.approx(4000.0)

    # Electric output power (PV): 10 kWp, 50 m², 0 + 2 + 4 + 2 kW in steps of 1 h => 8 kWh AC, 0.8 kWh/kWp;
    # 50 kWh solar => 1.0 kWh/m² irradiation => PR = 0.8.
    pv = np.array([0.0, 2000.0, 4000.0, 2000.0])
    pv_stats = StateStatistics.electric_output_power(
        pv,
        rated_in_watt=10000.0,
        seconds_per_timestep=3600.0,
        module_area_in_square_metre=50.0,
        solar_consumption_in_kilowatt_hour=50.0,
    )
    assert pv_stats["energy_in_kilowatt_hour"] == pytest.approx(8.0)
    assert pv_stats["specific_yield_in_kilowatt_hour_per_kilowatt"] == pytest.approx(0.8)
    assert pv_stats["irradiation_on_modules_in_kilowatt_hour_per_square_metre"] == pytest.approx(1.0)
    assert pv_stats["performance_ratio"] == pytest.approx(0.8)
    assert (pv_stats["peak_in_watt"], pv_stats["module_area_in_square_metre"]) == (pytest.approx(4000.0), pytest.approx(50.0))
    # A night has no irradiation to relate the yield to; an array that books no solar energy says so with a None.
    for solar_in_kilowatt_hour, irradiation in ((0.0, 0.0), (None, None)):
        dark = StateStatistics.electric_output_power(
            np.zeros(4), rated_in_watt=10000.0, seconds_per_timestep=3600.0, module_area_in_square_metre=50.0,
            solar_consumption_in_kilowatt_hour=solar_in_kilowatt_hour,
        )
        assert dark["irradiation_on_modules_in_kilowatt_hour_per_square_metre"] == irradiation and dark["performance_ratio"] is None

    assert StateStatistics.start_counter(np.array([2.0, 3.0, 7.0]))["starts"] == pytest.approx(5.0)

    # Storage temperature: 2 steps < 40 °C, 2 steps >= 60 °C at 900 s => 0.5 h each.
    temps = np.array([35.0, 39.9, 40.0, 55.0, 60.0, 65.0])
    st_stats = StateStatistics.storage_temperature(temps, seconds_per_timestep=900.0)
    assert st_stats["min_in_celsius"] == pytest.approx(35.0)
    assert st_stats["max_in_celsius"] == pytest.approx(65.0)
    assert st_stats["hours_below_40_celsius"] == pytest.approx(0.5)
    assert st_stats["hours_at_or_above_60_celsius"] == pytest.approx(0.5)

    # SOC: rises +0.4 then falls -0.3 then rises +0.5 => 0.9 equivalent full cycles.
    soc_stats = StateStatistics.state_of_charge(np.array([0.2, 0.6, 0.3, 0.8]), capacity_in_kilowatt_hour=10.0)
    assert soc_stats["mean_state_of_charge"] == pytest.approx(0.475)
    assert soc_stats["capacity_in_kilowatt_hour"] == pytest.approx(10.0)
    assert soc_stats["equivalent_full_cycles"] == pytest.approx(0.9)

    in_stats = StateStatistics.indoor_air_temperature(np.array([19.5, 21.0, 23.2]))
    assert (in_stats["min_in_celsius"], in_stats["max_in_celsius"]) == (pytest.approx(19.5), pytest.approx(23.2))
    people = StateStatistics.occupants(np.array([2.0, 4.0, 3.0]))
    assert (people["mean_occupants"], people["maximum_occupants"]) == (pytest.approx(3.0), pytest.approx(4.0))


@pytest.mark.base
def test_balance_report_writes_schema_7_states_and_site_from_tagged_outputs(tmp_path: Path) -> None:
    """EnergyBalanceReport writes schema 7 with statistics.states and statistics.site including PV PR."""
    pv_ac = cp.ComponentOutput(
        "PV",
        "ElectricityOutput",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.WATT,
        component_id=ComponentID("PV"),
        energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        statistic=StatisticTag(lt.StatisticRole.ELECTRIC_OUTPUT_POWER, rated_in_watt=5000.0, module_area_in_square_metre=25.0),
    )
    pv_sun = cp.ComponentOutput(
        "PV",
        "SolarPowerOnModulesInWatt",
        lt.LoadTypes.IRRADIANCE,
        lt.Units.WATT,
        component_id=ComponentID("PV"),
        energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.SOLAR),
    )
    pv_loss = cp.ComponentOutput(
        "PV",
        "ModuleLossInWatt",
        lt.LoadTypes.HEATING,
        lt.Units.WATT,
        component_id=ComponentID("PV"),
        energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.SOLAR),
    )
    weather_out = cp.ComponentOutput(
        "Weather",
        "TemperatureOutside",
        lt.LoadTypes.TEMPERATURE,
        lt.Units.CELSIUS,
        component_id=ComponentID("Weather"),
        statistic=StatisticTag(lt.StatisticRole.OUTDOOR_AIR_TEMPERATURE),
    )
    index = pd.date_range("2021-01-01", periods=4, freq="12h")
    df = pd.DataFrame(
        {
            "PV - ElectricityOutput [W]": [0.0, 1000.0, 0.0, 1000.0],
            "PV - SolarPowerOnModulesInWatt [W]": [0.0, 6250.0, 0.0, 6250.0],
            "PV - ModuleLossInWatt [W]": [0.0, 5250.0, 0.0, 5250.0],
            "Weather - TemperatureOutside [°C]": [2.0, 4.0, -5.0, -3.0],
        },
        index=index,
    )
    report = EnergyBalanceReport(df, [pv_ac, pv_sun, pv_loss, weather_out], [], seconds_per_timestep=3600.0)
    written = json.loads(report.write(str(tmp_path), with_html=False).read_text(encoding="utf-8"))
    assert written["schema"] == "hisim.energy_balance/8"
    assert written["statistics"]["site"] == {"coldest_day": "2021-01-02", "coldest_day_mean_outdoor_in_celsius": pytest.approx(-4.0)}
    pv_state = written["statistics"]["states"]["PV"]["ElectricityOutput"]
    # 2 kWh AC / 5 kWp = 0.4 kWh/kWp; 12.5 kWh solar / 25 m² = 0.5 kWh/m² => PR = 0.8
    assert pv_state["performance_ratio"] == pytest.approx(0.8)


@pytest.mark.base
def test_the_report_states_every_role_and_adds_up_the_circuits_of_one_generator() -> None:
    """Each role reaches its own statistic with its tag's number, and a boiler's two circuits give one entry.

    Catches: a role without a statistic, a rating or capacity lost on the way, the coldest day not reaching the
    generators, a second outdoor sensor deciding the coldest day, and a generator whose entry holds only one of its
    circuits.
    """
    role = lt.StatisticRole
    boiler = StatisticTag(role.THERMAL_OUTPUT_POWER, rated_in_watt=10000.0)
    outputs = [
        TaggedRun.output("Boiler", "HeatSh", lt.Units.WATT, boiler),
        TaggedRun.output("Boiler", "HeatDhw", lt.Units.WATT, boiler),
        TaggedRun.output("Boiler", "Starts", lt.Units.ANY, StatisticTag(role.START_COUNTER)),
        TaggedRun.output("Weather", "Outside", lt.Units.CELSIUS, StatisticTag(role.OUTDOOR_AIR_TEMPERATURE)),
        TaggedRun.output("Tank", "Water", lt.Units.CELSIUS, StatisticTag(role.STORAGE_TEMPERATURE)),
        TaggedRun.output("Battery", "Charge", lt.Units.ANY, StatisticTag(role.STATE_OF_CHARGE, capacity_in_kilowatt_hour=9.0)),
        TaggedRun.output("Building", "Indoor", lt.Units.CELSIUS, StatisticTag(role.INDOOR_AIR_TEMPERATURE)),
        TaggedRun.output("Household", "People", lt.Units.ANY, StatisticTag(role.OCCUPANTS)),
        TaggedRun.output("Turbine", "Power", lt.Units.WATT, StatisticTag(role.ELECTRIC_OUTPUT_POWER, rated_in_watt=2000.0)),
        TaggedRun.output("SecondWeather", "Outside", lt.Units.CELSIUS, StatisticTag(role.OUTDOOR_AIR_TEMPERATURE)),
    ]
    columns: List[List[float]] = [
        [8000.0, 4000.0, 0.0, 3000.0],
        [2000.0, 0.0, 0.0, 3000.0],
        [1.0, 1.0, 1.0, 2.0],
        [5.0, 5.0, -5.0, -3.0],
        [39.0, 50.0, 60.0, 61.0],
        [0.5, 0.7, 0.6, 0.9],
        [20.0, 21.0, 19.0, 20.0],
        [2.0, 0.0, 1.0, 1.0],
        [1000.0, 0.0, 0.0, 3000.0],
        [-20.0, -20.0, 9.0, 9.0],
    ]
    written = TaggedRun.statistics(outputs, columns)
    assert written["site"] == {"coldest_day": "2021-01-02", "coldest_day_mean_outdoor_in_celsius": pytest.approx(-4.0)}
    states = written["states"]
    assert states["Boiler"] == {
        "Starts": {"role": "start_counter", "starts": 1.0},
        "HeatSh + HeatDhw": {
            "role": "thermal_output_power",
            "rated_in_watt": 10000.0,
            "runtime_hours": pytest.approx(3.0),
            "full_load_hours": pytest.approx(2.0),
            "peak_in_watt": pytest.approx(10000.0),
            "peak_on_coldest_day_in_watt": pytest.approx(6000.0),
            "coldest_day": "2021-01-02",
            "coldest_day_mean_outdoor_in_celsius": pytest.approx(-4.0),
        },
    }
    assert states["Weather"] == {"Outside": {"role": "outdoor_air_temperature", "coldest_day": "2021-01-02", "coldest_day_mean_in_celsius": pytest.approx(-4.0)}}
    tank = states["Tank"]["Water"]
    assert (tank["hours_below_40_celsius"], tank["hours_at_or_above_60_celsius"]) == (pytest.approx(1.0), pytest.approx(2.0))
    assert states["Battery"]["Charge"]["capacity_in_kilowatt_hour"] == pytest.approx(9.0)
    assert states["Battery"]["Charge"]["equivalent_full_cycles"] == pytest.approx(0.5)
    assert states["Building"]["Indoor"] == {"role": "indoor_air_temperature", "min_in_celsius": 19.0, "max_in_celsius": 21.0}
    assert states["Household"]["People"] == {"role": "occupants", "mean_occupants": pytest.approx(1.0), "maximum_occupants": pytest.approx(2.0)}
    assert states["Turbine"]["Power"]["specific_yield_in_kilowatt_hour_per_kilowatt"] == pytest.approx(2.0)
    assert "performance_ratio" not in states["Turbine"]["Power"]
    assert {entry["role"] for component in states.values() for entry in component.values()} == {member.value for member in role}


@pytest.mark.base
def test_circuits_of_one_generator_with_different_ratings_are_refused() -> None:
    """Two ratings give the sum of the circuits none, so the report names the component instead of taking one of them."""
    outputs = [
        TaggedRun.output("Boiler", name, lt.Units.WATT, StatisticTag(lt.StatisticRole.THERMAL_OUTPUT_POWER, rated_in_watt=rating))
        for name, rating in (("HeatSh", 10000.0), ("HeatDhw", 5000.0))
    ]
    with pytest.raises(ValueError, match="Boiler tags its thermal outputs HeatSh, HeatDhw with different ratings"):
        TaggedRun.statistics(outputs, [[1.0], [1.0]])


@pytest.mark.base
def test_a_boiler_is_rated_by_its_heat_and_not_by_its_fuel() -> None:
    """The condensing gas boiler burns 12 kW and gives 12 kW times 0.877, its efficiency at full load, on both circuits."""
    boiler = GenericBoiler(TaggedRun.PARAMETERS, GenericBoilerConfig.preset_condensing_gas_12kw("Boiler"))
    tags = TaggedRun.tags(boiler)
    assert set(tags) == {GenericBoiler.ThermalPowerGenerationSh, GenericBoiler.ThermalOutputPowerDhw}
    for tag in tags.values():
        assert tag.role is lt.StatisticRole.THERMAL_OUTPUT_POWER
        assert tag.rated_in_watt == pytest.approx(10524.0)


@pytest.mark.base
def test_the_substation_and_the_electric_heater_tag_both_circuits_with_their_rating() -> None:
    """Both circuits carry the whole rating; a connection of 0 W has no tag and an impossible one is refused."""
    tags = TaggedRun.tags(TaggedRun.substation(15000.0))
    assert {name: tag.rated_in_watt for name, tag in tags.items()} == {
        DistrictHeating.ThermalOutputShPower: 15000.0, DistrictHeating.ThermalOutputDhwPower: 15000.0,
    }
    assert not TaggedRun.tags(TaggedRun.substation(0.0))
    for impossible_load_in_watt in (-1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="rated_in_watt must be finite and > 0"):
            TaggedRun.substation(impossible_load_in_watt)
    config = ElectricHeatingConfig.preset_resistive("ElectricHeating")
    config.maximum_electric_power_w = 6000.0
    tags = TaggedRun.tags(ElectricHeating(TaggedRun.PARAMETERS, config))
    assert {name: tag.rated_in_watt for name, tag in tags.items()} == {
        ElectricHeating.ThermalOutputShPower: 6000.0, ElectricHeating.ThermalOutputDhwPower: 6000.0,
    }


@pytest.mark.base
@pytest.mark.parametrize(
    "module_name, database, area_in_square_metre",
    [
        ("Trina Solar TSM-435NE09RC.05", PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE, 4000.0 / 435.16 * 1.98),
        # its name says 250 W, its database row 8.0822 A times 29.2011 V
        ("Hanwha HSL60P6-PA-4-250T [2013]", PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE, 4000.0 / (8.0822 * 29.2011) * 1.65),
        # a module without a row in the sizing table
        ("Ablytek 6MN6A270", PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE, 4000.0 / (8.81 * 30.72) * 1.627),
    ],
)
def test_the_array_states_the_module_area_its_solar_power_is_computed_for(
    module_name: str, database: PVLibModuleAndInverterEnum, area_in_square_metre: float
) -> None:
    """The tag's module area comes from the database row the producer reads, for every module of the database.

    Catches: an irradiation and a performance ratio computed with another area than the simulated solar power.
    """
    tag = TaggedRun.tags(TaggedRun.array(4000.0, module_name, database))[PVSystem.ElectricityOutput]
    assert tag.rated_in_watt == 4000.0
    assert tag.module_area_in_square_metre == pytest.approx(area_in_square_metre, rel=1e-4)


@pytest.mark.base
def test_an_array_of_no_power_has_no_statistics() -> None:
    """An array of 0 W is allowed; it has no yield per kW, so it carries no tag."""
    assert not TaggedRun.tags(TaggedRun.array(0.0))


@pytest.mark.base
def test_the_batteries_state_the_capacity_they_are_simulated_with() -> None:
    """The named bslib system S2 has 8.99 kWh whatever the configuration says; the generic one takes the configured 13.5 kWh."""
    for system_id, capacity_in_kilowatt_hour in (("SG1", 13.5), ("S2", 8.99)):
        config = BatteryConfig(
            installation_location=lt.InstallationLocation.UNHEATED_SPACE,
            component_id=ComponentID(name="Battery"),
            system_id=system_id,
            custom_pv_inverter_power_generic_in_watt=5000.0,
            custom_battery_capacity_generic_in_kilowatt_hour=13.5,
        )
        tag = TaggedRun.tags(Battery(TaggedRun.PARAMETERS, config))[Battery.StateOfCharge]
        assert tag.capacity_in_kilowatt_hour == pytest.approx(capacity_in_kilowatt_hour)


@pytest.mark.base
@pytest.mark.parametrize("system_id, capacity_in_kilowatt_hour", [("SG1", 30.0), ("S2", 8.99)])
def test_a_car_battery_stores_what_it_charges_in_the_capacity_it_states(system_id: str, capacity_in_kilowatt_hour: float) -> None:
    """The tag, the stored energy and the discharge use bslib's capacity, which a named system has whatever is configured.

    One step of 900 s charges with 3 kW and the next discharges 2 kW. Catches the configured 30 kWh beside S2's 8.99 kWh:
    the battery would store three times the energy it takes, with a loss of its cells of -6.5 kW.
    """
    config = CarBatteryConfig.preset_standard("CarBattery")
    config.system_id = system_id
    car_battery = CarBattery(TaggedRun.PARAMETERS, config)
    assert TaggedRun.tags(car_battery)[CarBattery.StateOfCharge].capacity_in_kilowatt_hour == pytest.approx(capacity_in_kilowatt_hour)
    command = cp.ComponentOutput("Controller", "Target", lt.LoadTypes.ELECTRICITY, lt.Units.WATT, component_id=ComponentID("Controller"))
    car_battery.p_set.source_output = command
    fft.add_global_index_of_components([car_battery, command])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([car_battery, command]))
    stsv.values[command.global_index] = 3000.0
    car_battery.i_simulate(0, stsv, False)
    assert 0.0 < stsv.values[car_battery.cell_loss_channel.global_index] < 100.0
    charge_before_the_drive = car_battery.state.soc
    stsv.values[command.global_index] = -2000.0
    car_battery.i_simulate(1, stsv, False)
    assert charge_before_the_drive - car_battery.state.soc == pytest.approx(0.5 / capacity_in_kilowatt_hour)


@pytest.mark.base
def test_the_heat_pump_tags_its_total_heat_and_its_start_counter() -> None:
    """The rating is the configured 10 kW of heat, and the outputs per circuit carry no tag, or their heat would count twice."""
    assert TaggedRun.tags(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)) == {
        MoreAdvancedHeatPumpHPLib.CounterOnOff: StatisticTag(lt.StatisticRole.START_COUNTER),
        MoreAdvancedHeatPumpHPLib.ThermalOutputPowerTotal: StatisticTag(lt.StatisticRole.THERMAL_OUTPUT_POWER, rated_in_watt=10000.0),
    }


@pytest.mark.extendedbase2
def test_heat_pump_twin_week_populates_every_statistic_role(tmp_path: Path) -> None:
    """One week of the composed heat-pump house writes every statistic role into balance_report.json."""
    root = Path(__file__).resolve().parents[1]
    text = (root / "energy_systems" / "household_heatpump_building_sizer.composed.energy_system.yaml").read_text(
        encoding="utf-8"
    )
    es = tmp_path / "hp.energy_system.yaml"
    es.write_text(text.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"), encoding="utf-8")
    sp = tmp_path / "window.simulation.yaml"
    sp.write_text(
        yaml.safe_dump(
            {
                "start_date": "2021-01-01T00:00:00",
                "end_date": "2021-01-08T00:00:00",
                "seconds_per_timestep": 900,
                "country": "DE",
                "logging_level": 3,
                "post_processing_options": ["EXPORT_ENERGY_BALANCE"],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    res_dir = tmp_path / "results"
    run_energy_system(es, sp, result_directory=str(res_dir))
    report = json.loads((res_dir / "balance_report.json").read_text(encoding="utf-8"))
    assert report["schema"] == "hisim.energy_balance/8"
    states = report["statistics"]["states"]
    roles_present = {entry["role"] for comp in states.values() for entry in comp.values()}
    assert roles_present == {role.value for role in lt.StatisticRole}
    pv_entry = next(entry for comp in states.values() for entry in comp.values() if entry["role"] == "electric_output_power")
    assert pv_entry["performance_ratio"] is not None and 0.5 < pv_entry["performance_ratio"] < 1.1
    assert "2021-01-01" <= report["statistics"]["site"]["coldest_day"] <= "2021-01-07"
    storages = {(component, name) for component, entries in states.items() for name, entry in entries.items() if entry["role"] == "storage_temperature"}
    assert storages == {
        ("heating-Buffer", SimpleHotWaterStorage.WaterMeanTemperatureInStorage),
        ("dhw-DHWStorage", SimpleDHWStorage.WaterTemperatureAtEndOfStepInCelsius),
    }, sorted(states)

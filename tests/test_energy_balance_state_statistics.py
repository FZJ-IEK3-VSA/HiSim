"""Tests for StatisticTag, StateStatistics and balance_report.json schema 7 (hisim-sankey-mpl-state-statistics-7c2e)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from hisim import component as cp, loadtypes as lt
from hisim.config import ComponentID
from hisim.energy_port import EnergyPort, StatisticTag
from hisim.energy_system.executor import run_energy_system
from hisim.postprocessing.energy_balance.export import EnergyBalanceReport
from hisim.postprocessing.energy_balance.statistics import StateStatistics


@pytest.mark.base
def test_statistic_tag_refuses_invalid_metadata_and_wrong_units() -> None:
    """StatisticTag validates required metadata and ComponentOutput refuses a mismatched unit."""
    with pytest.raises(ValueError, match="requires rated_in_watt"):
        StatisticTag(lt.StatisticRole.THERMAL_OUTPUT_POWER)
    with pytest.raises(ValueError, match="requires capacity_in_kilowatt_hour"):
        StatisticTag(lt.StatisticRole.STATE_OF_CHARGE)
    with pytest.raises(ValueError, match="does not accept module_area_in_square_metre"):
        StatisticTag(lt.StatisticRole.THERMAL_OUTPUT_POWER, rated_in_watt=5000.0, module_area_in_square_metre=10.0)
    with pytest.raises(ValueError, match="must be finite and > 0"):
        StatisticTag(lt.StatisticRole.ELECTRIC_OUTPUT_POWER, rated_in_watt=0.0)
    with pytest.raises(ValueError, match="does not fit unit"):
        cp.ComponentOutput(
            "Boiler",
            "SupplyTemp",
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            component_id=ComponentID("Boiler"),
            statistic=StatisticTag(lt.StatisticRole.THERMAL_OUTPUT_POWER, rated_in_watt=10000.0),
        )
    with pytest.raises(ValueError, match="does not fit unit"):
        cp.ComponentOutput(
            "Tank",
            "Power",
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            component_id=ComponentID("Tank"),
            statistic=StatisticTag(lt.StatisticRole.STORAGE_TEMPERATURE),
        )


@pytest.mark.base
def test_state_statistics_pure_functions_on_hand_built_arrays() -> None:
    """Every static function of StateStatistics produces exact values on hand-built arrays."""
    idx = pd.date_range("2021-01-01", periods=8, freq="6h")
    outdoor = np.array([4.0, 2.0, 0.0, 2.0, -6.0, -8.0, -4.0, -6.0])
    out_stats = StateStatistics.outdoor_air_temperature(outdoor, index=idx)
    assert out_stats["coldest_day"] == "2021-01-02"
    assert out_stats["coldest_day_mean_in_celsius"] == pytest.approx(-6.0)

    # Thermal output power: 4 active steps (>1 W), 900 s each => 1.0 h runtime; sum=12000.5 W * 0.25 h / 4000 W.
    th = np.array([0.0, 0.5, 2000.0, 4000.0, 0.0, 3000.0, 3000.0, 0.0])
    th_stats = StateStatistics.thermal_output_power(
        th,
        rated_in_watt=4000.0,
        seconds_per_timestep=900.0,
        index=idx,
        coldest_day=out_stats["coldest_day"],
        coldest_day_mean_outdoor_in_celsius=out_stats["coldest_day_mean_in_celsius"],
    )
    assert th_stats["runtime_hours"] == pytest.approx(1.0)
    assert th_stats["full_load_hours"] == pytest.approx(12000.5 * 0.25 / 4000.0)
    assert th_stats["peak_in_watt"] == pytest.approx(4000.0)
    assert th_stats["peak_on_coldest_day_in_watt"] == pytest.approx(3000.0)
    assert th_stats["coldest_day"] == "2021-01-02"

    # Electric output power (PV): 10 kWp, 50 m², 4 steps of 2000 W at 3600 s => 8 kWh AC, 0.8 kWh/kWp;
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
    assert soc_stats["equivalent_full_cycles"] == pytest.approx(0.9)

    in_stats = StateStatistics.indoor_air_temperature(np.array([19.5, 21.0, 23.2]))
    assert (in_stats["min_in_celsius"], in_stats["max_in_celsius"]) == (pytest.approx(19.5), pytest.approx(23.2))
    assert StateStatistics.occupants(np.array([2.0, 4.0, 3.0]))["mean_occupants"] == pytest.approx(3.0)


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
    assert written["schema"] == "hisim.energy_balance/7"
    assert written["statistics"]["site"] == {"coldest_day": "2021-01-02", "coldest_day_mean_outdoor_in_celsius": -4.0}
    pv_state = written["statistics"]["states"]["PV"]["ElectricityOutput"]
    # 2 kWh AC / 5 kWp = 0.4 kWh/kWp; 12.5 kWh solar / 25 m² = 0.5 kWh/m² => PR = 0.8
    assert pv_state["performance_ratio"] == pytest.approx(0.8)


@pytest.mark.extendedbase2
def test_heat_pump_twin_week_populates_every_statistic_role(tmp_path: Path) -> None:
    """One week of the composed heat-pump house writes every role of spec §5.2 into balance_report.json."""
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
    assert report["schema"] == "hisim.energy_balance/7"
    states = report["statistics"]["states"]
    roles_present = {entry["role"] for comp in states.values() for entry in comp.values()}
    assert roles_present == {role.value for role in lt.StatisticRole}
    pv_entry = next(entry for comp in states.values() for entry in comp.values() if entry["role"] == "electric_output_power")
    assert pv_entry["performance_ratio"] is not None and 0.5 < pv_entry["performance_ratio"] < 1.1
    assert report["statistics"]["site"]["coldest_day"] is not None

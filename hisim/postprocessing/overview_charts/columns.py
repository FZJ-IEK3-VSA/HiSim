"""Generalized column discovery and unit conversion for system overview charts.

Matches HiSim result DataFrame columns by structured field name, load type, unit, and
component role hints rather than hardcoded component instance names, summing multiple
instances (such as multi-orientation PV arrays) automatically.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, List, Optional, Sequence

import pandas as pd

_COLUMN_PATTERN: Final[re.Pattern[str]] = re.compile(r"^(?P<comp>.+?)\s+-\s+(?P<field>.+?)\s+\[(?P<load>.+?)\s+-\s+(?P<unit>.+?)\]$")


@dataclass(frozen=True)
class ParsedColumn:
    """Structured metadata extracted from one HiSim result DataFrame column header."""

    raw_name: str
    component_name: str
    field_name: str
    load_type: str
    unit: str


@dataclass(frozen=True)
class HeatPumpSeries:
    """Extracted heat pump power, temperature, and defrost series."""

    thermal_sh_in_kw: Optional[pd.Series]
    thermal_dhw_in_kw: Optional[pd.Series]
    elec_sh_in_kw: Optional[pd.Series]
    elec_dhw_in_kw: Optional[pd.Series]
    elec_total_in_kw: Optional[pd.Series]
    elec_rod_in_kw: Optional[pd.Series]
    supply_temp_sh_in_celsius: Optional[pd.Series]
    supply_temp_dhw_in_celsius: Optional[pd.Series]
    defrost_heat_in_kw: Optional[pd.Series]


@dataclass(frozen=True)
class ThermalGeneratorSeries:
    """Generalized space-heating and DHW thermal generator output and input series."""

    label: str
    thermal_sh_in_kw: Optional[pd.Series]
    thermal_dhw_in_kw: Optional[pd.Series]
    thermal_total_in_kw: Optional[pd.Series]
    elec_sh_in_kw: Optional[pd.Series]
    elec_dhw_in_kw: Optional[pd.Series]
    elec_total_in_kw: Optional[pd.Series]
    is_heat_pump: bool


def parse_column_name(column: str) -> ParsedColumn:
    """Parse a HiSim column header into component, field, load type, and unit."""
    match = _COLUMN_PATTERN.match(column.strip())
    if match:
        return ParsedColumn(
            raw_name=column,
            component_name=match.group("comp").strip(),
            field_name=match.group("field").strip(),
            load_type=match.group("load").strip(),
            unit=match.group("unit").strip(),
        )
    return ParsedColumn(raw_name=column, component_name="", field_name=column.strip(), load_type="", unit="")


def find_columns(
    df: pd.DataFrame,
    *,
    field_names: Sequence[str],
    component_hints: Sequence[str] = (),
    exclude_component_hints: Sequence[str] = (),
    load_types: Sequence[str] = (),
    units: Sequence[str] = (),
) -> List[str]:
    """Locate all columns matching exact field names plus optional component/load/unit filters."""
    target_fields = {name.lower() for name in field_names}
    inc_hints = tuple(hint.lower() for hint in component_hints)
    exc_hints = tuple(hint.lower() for hint in exclude_component_hints)
    target_loads = {lt_name.lower() for lt_name in load_types}
    target_units = {unit_name.lower() for unit_name in units}

    matches: List[str] = []
    for col in df.columns:
        parsed = parse_column_name(str(col))
        if parsed.field_name.lower() not in target_fields:
            continue
        comp_low = parsed.component_name.lower()
        if inc_hints and not any(hint in comp_low for hint in inc_hints):
            continue
        if exc_hints and any(hint in comp_low for hint in exc_hints):
            continue
        if target_loads and parsed.load_type.lower() not in target_loads:
            continue
        if target_units and parsed.unit.lower() not in target_units:
            continue
        matches.append(str(col))
    return matches


def convert_power_to_kw(series: pd.Series, column_name: str) -> pd.Series:
    """Convert a power series in W or kW to kW based on its column header unit."""
    unit = parse_column_name(column_name).unit.lower()
    numeric = pd.to_numeric(series, errors="coerce").astype(float)
    if unit == "kw":
        return numeric
    return numeric / 1000.0


def convert_energy_to_kwh(series: pd.Series, column_name: str, timestep_in_hours: float) -> pd.Series:
    """Convert a step energy (Wh/kWh) or power (W/kW) series into per-step kWh."""
    unit = parse_column_name(column_name).unit.lower()
    numeric = pd.to_numeric(series, errors="coerce").astype(float)
    if unit == "kwh":
        return numeric
    if unit == "wh":
        return numeric / 1000.0
    if unit == "kw":
        return numeric * timestep_in_hours
    return numeric * timestep_in_hours / 1000.0


def first_series(
    df: pd.DataFrame,
    *,
    field_names: Sequence[str],
    component_hints: Sequence[str] = (),
    exclude_component_hints: Sequence[str] = (),
    load_types: Sequence[str] = (),
    units: Sequence[str] = (),
    power_to_kw: bool = False,
) -> Optional[pd.Series]:
    """Return the first matching series (ordered by ``field_names`` priority), or None."""
    for field_name in field_names:
        cols = find_columns(
            df,
            field_names=(field_name,),
            component_hints=component_hints,
            exclude_component_hints=exclude_component_hints,
            load_types=load_types,
            units=units,
        )
        if cols:
            col = cols[0]
            series = pd.to_numeric(df[col], errors="coerce").astype(float)
            return convert_power_to_kw(series, col) if power_to_kw else series
    return None


def sum_series(
    df: pd.DataFrame,
    *,
    field_names: Sequence[str],
    component_hints: Sequence[str] = (),
    exclude_component_hints: Sequence[str] = (),
    load_types: Sequence[str] = (),
    units: Sequence[str] = (),
    power_to_kw: bool = False,
) -> Optional[pd.Series]:
    """Sum all columns matching ``field_names`` (e.g. multiple PV arrays), or return None."""
    cols = find_columns(
        df,
        field_names=field_names,
        component_hints=component_hints,
        exclude_component_hints=exclude_component_hints,
        load_types=load_types,
        units=units,
    )
    if not cols:
        return None
    total = pd.Series(0.0, index=df.index, dtype=float)
    for col in cols:
        series = pd.to_numeric(df[col], errors="coerce").astype(float)
        total = total + (convert_power_to_kw(series, col) if power_to_kw else series)
    return total


def get_grid_import_in_kw(df: pd.DataFrame, timestep_in_hours: float = 0.25) -> Optional[pd.Series]:
    """Return grid electrical import power in kW (positive values)."""
    power = sum_series(df, field_names=("ElectricityFromGridInWatt",), power_to_kw=True)
    if power is not None:
        return power
    energy_cols = find_columns(df, field_names=("ElectricityFromGrid",), units=("Wh", "kWh"))
    if energy_cols:
        total = pd.Series(0.0, index=df.index, dtype=float)
        for col in energy_cols:
            total = total + convert_energy_to_kwh(df[col], col, timestep_in_hours) / max(timestep_in_hours, 1e-9)
        return total
    return None


def get_grid_export_in_kw(df: pd.DataFrame, timestep_in_hours: float = 0.25) -> Optional[pd.Series]:
    """Return grid electrical export power in kW (positive values)."""
    power = sum_series(df, field_names=("ElectricityToGridInWatt",), power_to_kw=True)
    if power is not None:
        return power
    energy_cols = find_columns(df, field_names=("ElectricityToGrid",), units=("Wh", "kWh"))
    if energy_cols:
        total = pd.Series(0.0, index=df.index, dtype=float)
        for col in energy_cols:
            total = total + convert_energy_to_kwh(df[col], col, timestep_in_hours) / max(timestep_in_hours, 1e-9)
        return total
    return None


def get_signed_net_grid_in_kw(df: pd.DataFrame, timestep_in_hours: float = 0.25) -> Optional[pd.Series]:
    """Return signed net grid power in kW (positive = export to grid, negative = import from grid)."""
    export_kw = get_grid_export_in_kw(df, timestep_in_hours)
    import_kw = get_grid_import_in_kw(df, timestep_in_hours)
    if export_kw is not None and import_kw is not None:
        return export_kw - import_kw
    if import_kw is not None:
        return -import_kw
    if export_kw is not None:
        return export_kw
    return None


def get_daily_net_grid_in_kwh(df: pd.DataFrame, timestep_in_hours: float) -> Optional[pd.Series]:
    """Return daily signed net grid energy in kWh/day (+ export, - import)."""
    exp_cols = find_columns(df, field_names=("ElectricityToGrid",), units=("Wh", "kWh"))
    imp_cols = find_columns(df, field_names=("ElectricityFromGrid",), units=("Wh", "kWh"))
    if exp_cols and imp_cols:
        exp_kwh = pd.Series(0.0, index=df.index, dtype=float)
        for col in exp_cols:
            exp_kwh = exp_kwh + convert_energy_to_kwh(df[col], col, timestep_in_hours)
        imp_kwh = pd.Series(0.0, index=df.index, dtype=float)
        for col in imp_cols:
            imp_kwh = imp_kwh + convert_energy_to_kwh(df[col], col, timestep_in_hours)
        return (exp_kwh - imp_kwh).resample("D").sum()
    net_kw = get_signed_net_grid_in_kw(df, timestep_in_hours)
    if net_kw is not None:
        return (net_kw * timestep_in_hours).resample("D").sum()
    return None


def get_pv_output_in_kw(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return total PV AC electrical power in kW summed across all PV arrays."""
    pv = sum_series(df, field_names=("ElectricityOutput",), component_hints=("pv", "photovoltaic"), load_types=("Electricity",), power_to_kw=True)
    if pv is not None:
        return pv
    return sum_series(
        df,
        field_names=("ElectricityOutput",),
        exclude_component_hints=("battery", "grid", "meter", "chp", "wind", "fuelcell"),
        load_types=("Electricity",),
        power_to_kw=True,
    )


def get_household_elec_in_kw(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return household appliance electrical demand in kW."""
    series = sum_series(df, field_names=("ElectricalPowerConsumption",), component_hints=("household", "occupancy", "lpg", "utsp", "resident"), power_to_kw=True)
    if series is not None:
        return series
    return sum_series(df, field_names=("ElectricalPowerConsumption",), power_to_kw=True)


def get_battery_soc_in_percent(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return battery state of charge scaled to 0..100 %."""
    soc = first_series(df, field_names=("StateOfCharge",), component_hints=("battery", "bess", "storage"), exclude_component_hints=("car", "ev", "vehicle"))
    if soc is None:
        soc = first_series(df, field_names=("StateOfCharge",), exclude_component_hints=("car", "ev", "vehicle"))
    if soc is None:
        return None
    if float(soc.max()) <= 1.05:
        return soc * 100.0
    return soc


def get_ems_temp_shift_in_kelvin(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return EMS thermal storage temperature raise in Kelvin (average of SH and DHW shifts)."""
    sh_mod = first_series(df, field_names=("SpaceHeatingWaterStorageTemperatureModifier",))
    dhw_mod = first_series(df, field_names=("DomesticHotWaterStorageTemperatureModifier",))
    if sh_mod is not None and dhw_mod is not None:
        return (sh_mod + dhw_mod) / 2.0
    if sh_mod is not None:
        return sh_mod
    if dhw_mod is not None:
        return dhw_mod
    return first_series(df, field_names=("BuildingTemperatureModifierInKelvin",))


def get_emitter_inlet_temp_in_celsius(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return heat distribution emitter inlet water temperature in °C."""
    series = first_series(df, field_names=("WaterTemperatureInlet", "EffectiveSupplyTemperatureInCelsius"), component_hints=("heatdistribution", "hds", "emitter"))
    if series is not None:
        return series
    return first_series(df, field_names=("WaterTemperatureInlet",))


def get_emitter_return_temp_in_celsius(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return heat distribution emitter return water temperature in °C."""
    return first_series(df, field_names=("WaterTemperatureOutput",), component_hints=("heatdistribution", "hds", "emitter"))


def get_emitter_mass_flow_in_kg_per_second(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return heat distribution water mass flow rate in kg/s."""
    return first_series(df, field_names=("WaterMassFlowHDS", "WaterMassFlow"), component_hints=("heatdistribution", "hds", "emitter"))


def get_building_heat_delivered_in_kw(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return space heating thermal power delivered to the building in kW."""
    series = first_series(df, field_names=("HeatDeliveredInWatt", "ThermalPowerDelivered"), component_hints=("heatdistribution", "hds", "emitter"), power_to_kw=True)
    if series is not None:
        return series
    return first_series(df, field_names=("TotalThermalPowerToResidence",), component_hints=("building",), power_to_kw=True)


def get_indoor_air_temp_in_celsius(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return building indoor air temperature in °C."""
    series = first_series(df, field_names=("TemperatureIndoorAir", "TemperatureMean"), component_hints=("building",))
    if series is not None:
        return series
    return first_series(df, field_names=("TemperatureIndoorAir",))


def get_outdoor_temp_in_celsius(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return outdoor ambient air temperature in °C."""
    series = first_series(df, field_names=("TemperatureOutside",), component_hints=("weather",))
    if series is not None:
        return series
    return first_series(df, field_names=("TemperatureOutside",))


def get_dhw_tank_temp_in_celsius(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return domestic hot water cylinder temperature in °C."""
    return first_series(
        df,
        field_names=("WaterTemperatureAtEndOfStepInCelsius", "WaterTemperatureInCelsius", "MeanWaterTemperatureInCelsius", "WaterTemperature"),
        component_hints=("dhw", "domestic", "hotwater", "warmwater"),
        exclude_component_hints=("buffer", "spaceheating"),
    )


def get_dhw_draw_in_liter(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return warm water draw volume per step in liters."""
    return sum_series(df, field_names=("WaterConsumption",), units=("L", "l"))


def get_dhw_unmet_in_wh(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return unmet DHW thermal energy per step in Wh."""
    return sum_series(df, field_names=("ThermalEnergyUnmetDHWInWattHour",), units=("Wh",))


def get_heating_season(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return binary heating season flag (0/1) if present."""
    return first_series(df, field_names=("HeatingSeason",))


def get_hp_series(df: pd.DataFrame) -> Optional[HeatPumpSeries]:
    """Extract heat pump power, temperature, and defrost series; return None if absent."""
    th_sh = sum_series(df, field_names=("ThermalOutputPowerSH",), component_hints=("heatpump", "hp"), power_to_kw=True)
    th_dhw = sum_series(df, field_names=("ThermalOutputPowerDHW",), component_hints=("heatpump", "hp"), power_to_kw=True)
    el_sh = sum_series(df, field_names=("ElectricalInputPowerSH",), component_hints=("heatpump", "hp"), power_to_kw=True)
    el_dhw = sum_series(df, field_names=("ElectricalInputPowerDHW",), component_hints=("heatpump", "hp"), power_to_kw=True)
    el_tot = sum_series(df, field_names=("ElectricalInputPowerTotalHeatpump", "ElectricalInputPower"), component_hints=("heatpump", "hp"), power_to_kw=True)
    if th_sh is None and th_dhw is None:
        return None
    if el_tot is None and (el_sh is not None or el_dhw is not None):
        el_tot = (el_sh if el_sh is not None else pd.Series(0.0, index=df.index)) + (el_dhw if el_dhw is not None else pd.Series(0.0, index=df.index))
    return HeatPumpSeries(
        thermal_sh_in_kw=th_sh,
        thermal_dhw_in_kw=th_dhw,
        elec_sh_in_kw=el_sh,
        elec_dhw_in_kw=el_dhw,
        elec_total_in_kw=el_tot,
        elec_rod_in_kw=sum_series(df, field_names=("ElectricalInputPowerHeatingRod",), component_hints=("heatpump", "hp"), power_to_kw=True),
        supply_temp_sh_in_celsius=first_series(df, field_names=("TemperatureOutputSH",), component_hints=("heatpump", "hp")),
        supply_temp_dhw_in_celsius=first_series(df, field_names=("TemperatureOutputDHW",), component_hints=("heatpump", "hp")),
        defrost_heat_in_kw=sum_series(df, field_names=("DefrostHeatFromCircuitInWatt",), component_hints=("heatpump", "hp"), power_to_kw=True),
    )


def get_thermal_generator_series(df: pd.DataFrame) -> Optional[ThermalGeneratorSeries]:
    """Return generalized primary thermal generator outputs (HP, gas boiler, or district heating)."""
    hp = get_hp_series(df)
    if hp is not None:
        zeros = pd.Series(0.0, index=df.index, dtype=float)
        th_tot = (hp.thermal_sh_in_kw if hp.thermal_sh_in_kw is not None else zeros) + (hp.thermal_dhw_in_kw if hp.thermal_dhw_in_kw is not None else zeros)
        return ThermalGeneratorSeries(
            label="Heat Pump",
            thermal_sh_in_kw=hp.thermal_sh_in_kw,
            thermal_dhw_in_kw=hp.thermal_dhw_in_kw,
            thermal_total_in_kw=th_tot,
            elec_sh_in_kw=hp.elec_sh_in_kw,
            elec_dhw_in_kw=hp.elec_dhw_in_kw,
            elec_total_in_kw=hp.elec_total_in_kw,
            is_heat_pump=True,
        )
    th_generic = sum_series(
        df,
        field_names=("ThermalOutputPower", "ThermalOutputPowerSH", "ThermalPowerOutput"),
        component_hints=("gas", "boiler", "district", "heater", "chp"),
        power_to_kw=True,
    )
    if th_generic is not None:
        return ThermalGeneratorSeries(
            label="Heat Generator",
            thermal_sh_in_kw=th_generic,
            thermal_dhw_in_kw=None,
            thermal_total_in_kw=th_generic,
            elec_sh_in_kw=None,
            elec_dhw_in_kw=None,
            elec_total_in_kw=None,
            is_heat_pump=False,
        )
    return None

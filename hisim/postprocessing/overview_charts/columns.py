"""Generalized column discovery and unit conversion for system overview charts.

Matches HiSim result DataFrame columns by structured field name, load type, unit, and
component role hints rather than hardcoded component instance names, summing multiple
instances (such as multi-orientation PV arrays) automatically.
"""

from __future__ import annotations

import functools
import operator
import re
from dataclasses import dataclass
from typing import ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from hisim import loadtypes as lt, log
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.kpi_structure import KpiHelperClass


@dataclass(frozen=True)
class ParsedColumn:
    """Structured metadata extracted from one HiSim result DataFrame column header."""

    #: The header the simulator writes: "component - output [load type - unit]".
    HEADER_PATTERN: ClassVar[re.Pattern[str]] = re.compile(r"^(?P<comp>.+?)\s+-\s+(?P<field>.+?)\s+\[(?P<load>.+?)\s+-\s+(?P<unit>.+?)\]$")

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
    defrost_time_in_seconds: Optional[pd.Series]
    cooling_in_kw: Optional[pd.Series]


@dataclass(frozen=True)
class ThermalGeneratorSeries:
    """Space-heating and hot-water output and electrical input of the heat generators, in kW.

    ``thermal_total_in_kw`` is everything the generators deliver: the space heating, the hot water and the output of a
    generator that does not divide its heat between the two. With such a generator it is more than the sum of the parts,
    and without another one it stands alone.

    A heat pump also tells what it takes out of the rooms' heating circuit: ``cooling_in_kw`` and ``defrost_heat_in_kw``, both
    0 or more. Its ``thermal_sh_in_kw`` is what is left after them. ``defrost_time_in_seconds`` counts from the start of the run.
    """

    #: The outputs of the generators that are no heat pump: for the rooms, for the hot water and not divided.
    SPACE_HEATING_OUTPUTS: ClassVar[Tuple[str, ...]] = ("ThermalOutputPowerSh", "ThermalOutputShPower", "ThermalPowerOutputBuilding")
    HOT_WATER_OUTPUTS: ClassVar[Tuple[str, ...]] = ("ThermalOutputPowerDhw", "ThermalOutputDhwPower", "ThermalPowerOutputDHW")
    UNDIVIDED_OUTPUTS: ClassVar[Tuple[str, ...]] = ("ThermalOutputPower",)
    #: The output of the simple heat pump that heats the room directly.
    SIMPLE_HEAT_PUMP_OUTPUTS: ClassVar[Tuple[str, ...]] = ("Heating",)

    thermal_sh_in_kw: Optional[pd.Series]
    thermal_dhw_in_kw: Optional[pd.Series]
    thermal_total_in_kw: Optional[pd.Series]
    elec_sh_in_kw: Optional[pd.Series]
    elec_dhw_in_kw: Optional[pd.Series]
    elec_total_in_kw: Optional[pd.Series]
    is_heat_pump: bool
    cooling_in_kw: Optional[pd.Series] = None
    defrost_heat_in_kw: Optional[pd.Series] = None
    defrost_time_in_seconds: Optional[pd.Series] = None

    @property
    def undivided_in_kw(self) -> Optional[pd.Series]:
        """Return the heat of which no generator tells whether it is for the rooms or the hot water: the total less the two parts."""
        divided = sum_of_present(self.thermal_sh_in_kw, self.thermal_dhw_in_kw)
        return self.thermal_total_in_kw if self.thermal_total_in_kw is None or divided is None else self.thermal_total_in_kw - divided

    @property
    def label(self) -> str:
        """Return the name the charts show for the generator."""
        return "Heat Pump" if self.is_heat_pump else "Heat Generator"


def parse_column_name(column: str) -> ParsedColumn:
    """Parse a HiSim column header into component, field, load type, and unit.

    The header is the one :meth:`~hisim.contracts.run_record.ComponentOutputRecord.column_header` writes. Of a header of
    another form the whole text becomes the field name; the component, the load type and the unit are empty then.
    """
    match = ParsedColumn.HEADER_PATTERN.match(column.strip())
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
    component_names: Sequence[str] = (),
    component_hints: Sequence[str] = (),
    exclude_component_hints: Sequence[str] = (),
    load_types: Sequence[str] = (),
    units: Sequence[str] = (),
) -> List[str]:
    """Locate all columns matching exact field names plus optional component/load/unit filters.

    ``component_names`` are whole names; ``component_hints`` and ``exclude_component_hints`` are parts of names, so the
    hint "battery" also finds "CarBattery".
    """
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
        if component_names and parsed.component_name not in component_names:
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


def numeric_series(series: pd.Series) -> pd.Series:
    """Return a column as floats; a cell that is not a number raises ``ValueError``."""
    return pd.to_numeric(series, errors="raise").astype(float)


def refuse_not_finite(series: Mapping[str, Optional[pd.Series]]) -> None:
    """Refuse values that are not finite: they are a fault of the results, which a sum or a search for the lowest value hides.

    Args:
        series: The values by name; None for a series the run does not have.

    Raises:
        ValueError: If a value is not finite; the message has the names of the series.
    """
    not_finite = [name for name, values in series.items() if values is not None and not np.isfinite(values.to_numpy(dtype=float)).all()]
    if not_finite:
        raise ValueError(f"The results have values that are not finite in {', '.join(not_finite)}.")


def convert_power_to_kw(series: pd.Series, column_name: str) -> pd.Series:
    """Convert a power series to kW by the unit in its column header.

    Args:
        series: The values, in W or kW.
        column_name: The column's header, for example ``"Meter - ElectricityToGridInWatt [Electricity - W]"``.

    Returns:
        The power in kW.

    Raises:
        ValueError: If the header names another unit or none.
    """
    kw_per_unit: Dict[str, float] = {unit.value.lower(): factor for unit, factor in EnergyPort.POWER_UNITS_IN_KILOWATT.items()}
    unit = parse_column_name(column_name).unit
    if unit.lower() not in kw_per_unit:
        raise ValueError(f"The column {column_name!r} is read as a power, but its unit is {unit!r}, none of {', '.join(kw_per_unit)}.")
    return numeric_series(series) * kw_per_unit[unit.lower()]


def convert_energy_to_kwh(series: pd.Series, column_name: str, timestep_in_hours: float) -> pd.Series:
    """Convert an energy per step or a power to kWh per step by the unit in its column header.

    Args:
        series: The values, an energy per step (Wh, kWh, J or kJ) or a power (W or kW).
        column_name: The column's header.
        timestep_in_hours: The step length in hours.

    Returns:
        The energy per step in kWh.

    Raises:
        ValueError: If the header names another unit or none.
    """
    kwh_per_unit: Dict[str, float] = {unit.value.lower(): factor for unit, factor in EnergyPort.ENERGY_UNITS_IN_KILOWATT_HOUR.items()}
    kwh_per_unit |= {unit.value.lower(): factor * timestep_in_hours for unit, factor in EnergyPort.POWER_UNITS_IN_KILOWATT.items()}
    unit = parse_column_name(column_name).unit
    if unit.lower() not in kwh_per_unit:
        raise ValueError(f"The column {column_name!r} is read as an energy, but its unit is {unit!r}, none of {', '.join(kwh_per_unit)}.")
    return numeric_series(series) * kwh_per_unit[unit.lower()]


def first_series(
    df: pd.DataFrame,
    *,
    field_names: Sequence[str],
    component_names: Sequence[str] = (),
    component_hints: Sequence[str] = (),
    exclude_component_hints: Sequence[str] = (),
    units: Sequence[str] = (),
    power_to_kw: bool = False,
) -> Optional[pd.Series]:
    """Return the column of one component, the first match in the order of ``field_names``, or None.

    For quantities that cannot be summed, such as a temperature. Where several components publish the output, only the
    first is returned and a warning names it and the others; the series keeps its column header as its name, so a chart
    can say which component it shows.
    """
    for field_name in field_names:
        cols = find_columns(
            df,
            field_names=(field_name,),
            component_names=component_names,
            component_hints=component_hints,
            exclude_component_hints=exclude_component_hints,
            units=units,
        )
        if cols:
            col = cols[0]
            if len(cols) > 1:
                log.warning(f"Overview charts: {len(cols)} components publish {field_name}; only {col!r} is drawn, not {cols[1:]}.")
            return convert_power_to_kw(df[col], col) if power_to_kw else numeric_series(df[col])
    return None


def sum_series(
    df: pd.DataFrame,
    *,
    field_names: Sequence[str],
    component_names: Sequence[str] = (),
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
        component_names=component_names,
        component_hints=component_hints,
        exclude_component_hints=exclude_component_hints,
        load_types=load_types,
        units=units,
    )
    return sum_of_present(*(convert_power_to_kw(df[col], col) if power_to_kw else numeric_series(df[col]) for col in cols))


def powers_in_watt(df: pd.DataFrame, columns: Sequence[str]) -> pd.DataFrame:
    """Return power columns side by side, each converted from the unit in its header into W."""
    return pd.DataFrame({column: convert_power_to_kw(df[column], column) * 1000.0 for column in columns}, index=df.index)


def grid_power_in_kw(df: pd.DataFrame, power_field_name: str, energy_field_name: str, timestep_in_hours: float) -> Optional[pd.Series]:
    """Return one direction of the meters' exchange with the grid in kW, or None if no meter publishes it.

    Args:
        df: The results.
        power_field_name: The meter's power output, for example ``"ElectricityToGridInWatt"``; it is taken where it exists.
        energy_field_name: The meter's energy per step, for example ``"ElectricityToGrid"``, for results without the power.
        timestep_in_hours: The step length in hours.

    Returns:
        The power in kW, not negative, summed over the meters.
    """
    power = sum_series(df, field_names=(power_field_name,), power_to_kw=True)
    if power is not None:
        return power
    columns = find_columns(df, field_names=(energy_field_name,), units=("Wh", "kWh"))
    total_in_kwh = sum_of_present(*(convert_energy_to_kwh(df[column], column, timestep_in_hours) for column in columns))
    return None if total_in_kwh is None else total_in_kwh / timestep_in_hours


def get_grid_import_in_kw(df: pd.DataFrame, timestep_in_hours: float) -> Optional[pd.Series]:
    """Return grid electrical import power in kW (positive values)."""
    return grid_power_in_kw(df, "ElectricityFromGridInWatt", "ElectricityFromGrid", timestep_in_hours)


def get_grid_export_in_kw(df: pd.DataFrame, timestep_in_hours: float) -> Optional[pd.Series]:
    """Return grid electrical export power in kW (positive values)."""
    return grid_power_in_kw(df, "ElectricityToGridInWatt", "ElectricityToGrid", timestep_in_hours)


def get_signed_net_grid_in_kw(df: pd.DataFrame, timestep_in_hours: float) -> Optional[pd.Series]:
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


def get_pv_output_in_kw(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return the AC power all PV arrays generate, in kW, or None without one; what an inverter draws at night is no generation, as in the KPIs."""
    columns = find_columns(df, field_names=("ElectricityOutput",), component_hints=("pv", "photovoltaic"), load_types=("Electricity",))
    return KpiHelperClass.generated_power_in_watt(powers_in_watt(df, columns)) / 1000.0 if columns else None


def get_household_elec_in_kw(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return household appliance electrical demand in kW."""
    return sum_series(df, field_names=("ElectricalPowerConsumption",), component_hints=("household", "occupancy", "lpg", "utsp", "resident"), power_to_kw=True)


def get_house_load_in_kw(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return the electricity everything in the house uses, in kW, or None without an electricity meter.

    The meters count every device that takes electricity; they are the components that publish the import from the grid.
    The charging of the house's battery is subtracted, since that electricity is used later. What the battery draws while
    it idles is part of its charging power, but it is a use and stays, as in the KPIs; so does the charging of a car.
    Example: 3 kW at the meter's consumption with 2 kW into the battery is a load of 1 kW.
    """
    meters = tuple(parse_column_name(column).component_name for column in find_columns(df, field_names=("ElectricityFromGridInWatt",)))
    if not meters:
        return None
    consumption = sum_series(df, field_names=("ElectricityConsumptionInWatt",), component_hints=meters, power_to_kw=True)
    charging = get_battery_charging_in_kw(df)
    return consumption if consumption is None or charging is None else consumption - charging


def house_batteries(df: pd.DataFrame) -> Tuple[str, ...]:
    """Return the names of the house's batteries: the components that publish a "ChargingPower" of electricity.

    The battery of a car publishes the increase of its stored energy as well, but no "ChargingPower".
    """
    columns = find_columns(df, field_names=("ChargingPower",), load_types=("Electricity",))
    return tuple(parse_column_name(column).component_name for column in columns)


def get_battery_powers_in_kw(df: pd.DataFrame) -> Optional[Tuple[pd.Series, pd.Series]]:
    """Return the power that charges the house's batteries and the power they give back, in kW and at least 0, or None without one.

    What a battery draws while it idles is a part of its "ChargingPower" and left out, by the rule of the KPIs
    (:meth:`KpiHelperClass.battery_charging_and_discharging_power_in_watt`). Example: 10 W while it idles give 0 kW, 2000 W
    of charging give 2 kW.

    Raises:
        ValueError: If a battery draws more while it idles than it takes, or if a value is missing.
    """
    batteries = house_batteries(df)
    if not batteries:
        return None
    # The battery publishes its discharging as a negative power, so the two columns hold the signs of the one AC power.
    signed = powers_in_watt(df, find_columns(df, field_names=("ChargingPower", "DischargingPower"), component_names=batteries))
    standby = powers_in_watt(df, find_columns(df, field_names=("StandbyPowerInWatt",), component_names=batteries))
    charging, discharging = KpiHelperClass.battery_charging_and_discharging_power_in_watt(signed, standby.sum(axis=1, skipna=False))
    return charging / 1000.0, discharging / 1000.0


def get_battery_charging_in_kw(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return the power that charges the house's batteries, in kW, without what they draw while they idle, or None without one."""
    powers = get_battery_powers_in_kw(df)
    return None if powers is None else powers[0]


def get_battery_loss_in_kw(df: pd.DataFrame, timestep_in_hours: float) -> Optional[pd.Series]:
    """Return what the house's batteries lose while they charge and discharge, in kW, or None without a battery.

    It is the rule of the KPI "Battery losses" (:meth:`KpiHelperClass.compute_storage_losses_in_kilowatt_hour`), applied to
    each step. Example: 2 kWh into the battery, of which 1.9 kWh are stored, are a loss of 0.1 kWh.

    Args:
        df: The results.
        timestep_in_hours: The step length in hours.

    Returns:
        The loss by step or None.

    Raises:
        ValueError: If a battery does not publish its discharging or the increase of its stored energy.
    """
    powers = get_battery_powers_in_kw(df)
    if powers is None:
        return None
    batteries = house_batteries(df)
    stored_columns = find_columns(df, field_names=("StoredEnergyIncreaseInWattHour",), component_names=batteries, units=("Wh",))
    for columns in (find_columns(df, field_names=("DischargingPower",), component_names=batteries), stored_columns):
        silent = sorted(set(batteries) - {parse_column_name(column).component_name for column in columns})
        if silent:
            raise ValueError(f"The battery {', '.join(silent)} publishes no DischargingPower or no StoredEnergyIncreaseInWattHour.")
    charging_in_kw, discharging_in_kw = powers
    loss_in_kwh = KpiHelperClass.compute_storage_losses_in_kilowatt_hour(
        charged_energy_in_kilowatt_hour=charging_in_kw * timestep_in_hours,
        discharged_energy_in_kilowatt_hour=discharging_in_kw * timestep_in_hours,
        stored_energy_increase_in_kilowatt_hour=df[stored_columns].apply(numeric_series).sum(axis=1, skipna=False) / 1000.0,
    )
    return loss_in_kwh / timestep_in_hours


def get_battery_soc_in_percent(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return the state of charge of the house's battery in percent, without the batteries of cars.

    The house's battery is the component that publishes a "ChargingPower" of electricity beside its state of charge; the
    battery of a car and a controller that knows a state of charge do not. A share from 0 to 1, which has no unit, is
    converted; a column in percent is taken as it is.

    Raises:
        ValueError: If the state of charge has another unit.
    """
    batteries = house_batteries(df)
    soc = first_series(df, field_names=("StateOfCharge",), component_names=batteries) if batteries else None
    if soc is None:
        return None
    unit = parse_column_name(str(soc.name)).unit
    percent_per_unit = {lt.Units.ANY.value: 100.0, lt.Units.PERCENT.value: 1.0}
    if unit not in percent_per_unit:
        raise ValueError(f"The column {soc.name!r} is read as a state of charge, but its unit is {unit!r}, none of {', '.join(percent_per_unit)}.")
    return soc * percent_per_unit[unit]


class EnergyManagerRaiseOutputs:
    """The names of the outputs with which the energy manager raises a set temperature, in K above the one without surplus."""

    SPACE_HEATING_STORAGE: ClassVar[str] = "SpaceHeatingWaterStorageTemperatureModifier"
    HOT_WATER_STORAGE: ClassVar[str] = "DomesticHotWaterStorageTemperatureModifier"
    ROOMS: ClassVar[str] = "BuildingTemperatureModifierInKelvin"


def get_ems_temp_shift_in_kelvin(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return by how much the energy manager raises the storages' set temperature, in K.

    The energy manager publishes one raise for the space-heating storage and one for the hot-water storage; the larger
    of the two is returned. Example: 8 K for the space heating and 0 K for the hot water give 8 K. The raise of the
    room's set temperature is not part of it.
    """
    raises = [
        raise_in_kelvin
        for field_name in (EnergyManagerRaiseOutputs.SPACE_HEATING_STORAGE, EnergyManagerRaiseOutputs.HOT_WATER_STORAGE)
        if (raise_in_kelvin := first_series(df, field_names=(field_name,), units=("°C",))) is not None
    ]
    return functools.reduce(np.maximum, raises) if raises else None


def get_emitter_inlet_temp_in_celsius(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return the temperature of the water that enters the emitters, in °C.

    This is the supply behind the mixing valve of the heat distribution system. The water in front of the valve, its
    "WaterTemperatureInlet", can be hotter and is not what the emitters get.
    """
    return first_series(df, field_names=("EffectiveSupplyTemperatureInCelsius",), units=("°C",))


def get_emitter_return_temp_in_celsius(df: pd.DataFrame, component_names: Sequence[str] = ()) -> Optional[pd.Series]:
    """Return heat distribution circuit return water temperature (pipe-water mean while running) in °C, of the first system or of the first of those named."""
    hints = () if component_names else ("heatdistribution", "hds", "emitter")
    return first_series(df, field_names=("WaterTemperatureOutput",), component_names=component_names, component_hints=hints, units=("°C",))


def get_emitter_mass_flow_in_kg_per_second(df: pd.DataFrame, component_names: Sequence[str] = ()) -> Optional[pd.Series]:
    """Return the water the heat distribution system draws from the buffer or the generator, in kg/s.

    It is 0 while the emitters' pump stands still. While the valve mixes return water into a hotter supply, it is less
    than the flow through the emitters, so it does not give their heat together with the emitters' inlet temperature.
    It is that of the first system, or of the first of those named.
    """
    return first_series(df, field_names=("WaterMassFlowHDS",), component_names=component_names, units=("kg/s",))


def get_building_heat_delivered_in_kw(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return the heat the heat distribution system delivers to the building, in kW."""
    return first_series(df, field_names=("HeatDeliveredInWatt", "ThermalPowerDelivered"), component_hints=("heatdistribution", "hds", "emitter"), power_to_kw=True)


def get_indoor_air_temp_in_celsius(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return building indoor air temperature in °C."""
    return first_series(df, field_names=("TemperatureIndoorAir",), units=("°C",))


def get_heating_set_temp_of_comfort_kpis_in_celsius(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return the heating set temperature the building's comfort KPIs compare the room with, in °C, or None if the run tells none.

    It is that of the step, so that a night setback counts, but not more than the configured one, since a room that misses a
    raise for surplus electricity is not cold. Example: configured 20 °C are 16 °C in a setback of 4 K and 20 °C in a raise
    of 2 K. A step without a value in one of the two stays without one.
    """
    published = [
        set_temp
        for field_name in ("SetHeatingTemperatureOfStepInCelsius", "SetHeatingTemperatureInCelsius")
        if (set_temp := first_series(df, field_names=(field_name,), units=("°C",))) is not None
    ]
    return functools.reduce(np.minimum, published) if published else None


def get_outdoor_temp_in_celsius(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return outdoor ambient air temperature in °C."""
    return first_series(df, field_names=("TemperatureOutside",), units=("°C",))


def get_dhw_tank_temp_in_celsius(df: pd.DataFrame) -> Optional[pd.Series]:
    """Return the temperature of the domestic hot water tank in °C.

    The hints leave out "hotwater", since the space-heating buffer is a ``SimpleHotWaterStorage`` or a
    ``StratifiedHotWaterStorage``.
    """
    return first_series(
        df,
        field_names=("WaterTemperatureAtEndOfStepInCelsius",),
        component_hints=("dhw", "domestic", "warmwater"),
        exclude_component_hints=("buffer", "spaceheating"),
        units=("°C",),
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


def sum_of_present(*series: Optional[pd.Series]) -> Optional[pd.Series]:
    """Return the sum of the series that are not None, or None if all are."""
    present = [item for item in series if item is not None]
    return functools.reduce(operator.add, present) if present else None


def divide_rod_electricity(rod_in_kw: np.ndarray, heat_sh_in_kw: np.ndarray, heat_dhw_in_kw: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Divide the electricity of a heat pump's backup rod between the rooms and the hot water, step by step like the heat.

    The heat output of the heat pump contains the rod's heat, but the electricity published for each of the two uses is
    only the compressor's. Example: a rod with 2 kW in a step with 6 kW of heat for the rooms and 2 kW for the hot water
    counts with 1.5 kW for the rooms and 0.5 kW for the hot water.

    Args:
        rod_in_kw: The electricity of the rod.
        heat_sh_in_kw: The heat for the rooms; a negative value, heat taken out of the rooms' circuit, counts as none.
        heat_dhw_in_kw: The heat for the hot water, with the same rule.

    Returns:
        The rod's electricity for the rooms and for the hot water, both 0 in a step without heat.
    """
    for_rooms, for_hot_water = np.maximum(heat_sh_in_kw, 0.0), np.maximum(heat_dhw_in_kw, 0.0)
    heat = for_rooms + for_hot_water
    rod_per_heat = np.divide(rod_in_kw, heat, out=np.zeros_like(heat), where=heat > 0.0)
    return rod_per_heat * for_rooms, rod_per_heat * for_hot_water


def get_hp_series(df: pd.DataFrame) -> Optional[HeatPumpSeries]:
    """Extract heat pump power, temperature, and defrost series; return None if absent."""
    th_sh = sum_series(df, field_names=("ThermalOutputPowerSH",), component_hints=("heatpump", "hp"), power_to_kw=True)
    th_dhw = sum_series(df, field_names=("ThermalOutputPowerDHW",), component_hints=("heatpump", "hp"), power_to_kw=True)
    el_sh = sum_series(df, field_names=("ElectricalInputPowerSH",), component_hints=("heatpump", "hp"), power_to_kw=True)
    el_dhw = sum_series(df, field_names=("ElectricalInputPowerDHW",), component_hints=("heatpump", "hp"), power_to_kw=True)
    el_tot = sum_series(df, field_names=("ElectricalInputPowerTotalHeatpump", "ElectricalInputPower"), component_hints=("heatpump", "hp"), power_to_kw=True)
    if th_sh is None and th_dhw is None:
        return None
    if el_tot is None:
        el_tot = sum_of_present(el_sh, el_dhw)
    return HeatPumpSeries(
        thermal_sh_in_kw=th_sh,
        thermal_dhw_in_kw=th_dhw,
        elec_sh_in_kw=el_sh,
        elec_dhw_in_kw=el_dhw,
        elec_total_in_kw=el_tot,
        elec_rod_in_kw=sum_series(df, field_names=("ElectricalInputPowerHeatingRod",), component_hints=("heatpump", "hp"), power_to_kw=True),
        supply_temp_sh_in_celsius=first_series(df, field_names=("TemperatureOutputSH",), component_hints=("heatpump", "hp"), units=("°C",)),
        supply_temp_dhw_in_celsius=first_series(df, field_names=("TemperatureOutputDHW",), component_hints=("heatpump", "hp"), units=("°C",)),
        defrost_heat_in_kw=sum_series(df, field_names=("DefrostHeatFromCircuitInWatt",), component_hints=("heatpump", "hp"), power_to_kw=True),
        defrost_time_in_seconds=sum_series(df, field_names=("DefrostTimeInSeconds",), component_hints=("heatpump", "hp"), units=("s",)),
        cooling_in_kw=sum_series(df, field_names=("ThermalPowerDrawnForCooling",), component_hints=("heatpump", "hp"), power_to_kw=True),
    )


def get_simple_heat_pump_series(df: pd.DataFrame) -> Optional[ThermalGeneratorSeries]:
    """Return the heating of the simple heat pump that heats the room directly, or None without one.

    The device also cools. A step in which it cools counts as a step without heat and without electricity here.
    """
    heating_in_kw = sum_series(df, field_names=ThermalGeneratorSeries.SIMPLE_HEAT_PUMP_OUTPUTS, component_hints=("heatpump",), load_types=("Heating",), power_to_kw=True)
    if heating_in_kw is None:
        return None
    electricity_in_kw = sum_series(df, field_names=("ElectricityOutput",), component_hints=("heatpump",), load_types=("Electricity",), power_to_kw=True)
    electricity_for_heating_in_kw = None if electricity_in_kw is None else electricity_in_kw.where(heating_in_kw > 0.0, 0.0)
    return ThermalGeneratorSeries(
        thermal_sh_in_kw=heating_in_kw,
        thermal_dhw_in_kw=None,
        thermal_total_in_kw=heating_in_kw,
        elec_sh_in_kw=electricity_for_heating_in_kw,
        elec_dhw_in_kw=None,
        elec_total_in_kw=electricity_for_heating_in_kw,
        is_heat_pump=True,
    )


def get_thermal_generator_series(df: pd.DataFrame) -> Optional[ThermalGeneratorSeries]:
    """Return the output of the house's heat pump or, without one, of its other heat generators.

    The simple heat pump that heats the room directly is a heat pump too. The others are boilers, CHP units, district
    heating and electric heating; the fuel cell ``advanced_fuel_cell.CHP`` gives only a total. In a house with a heat pump
    and a second generator the second is left out.
    """
    hp = get_hp_series(df)
    if hp is not None:
        return ThermalGeneratorSeries(
            thermal_sh_in_kw=hp.thermal_sh_in_kw,
            thermal_dhw_in_kw=hp.thermal_dhw_in_kw,
            thermal_total_in_kw=sum_of_present(hp.thermal_sh_in_kw, hp.thermal_dhw_in_kw),
            elec_sh_in_kw=hp.elec_sh_in_kw,
            elec_dhw_in_kw=hp.elec_dhw_in_kw,
            elec_total_in_kw=hp.elec_total_in_kw,
            is_heat_pump=True,
            cooling_in_kw=hp.cooling_in_kw,
            defrost_heat_in_kw=hp.defrost_heat_in_kw,
            defrost_time_in_seconds=hp.defrost_time_in_seconds,
        )
    simple_heat_pump = get_simple_heat_pump_series(df)
    if simple_heat_pump is not None:
        return simple_heat_pump
    space_heating = sum_series(df, field_names=ThermalGeneratorSeries.SPACE_HEATING_OUTPUTS, power_to_kw=True)
    hot_water = sum_series(df, field_names=ThermalGeneratorSeries.HOT_WATER_OUTPUTS, power_to_kw=True)
    total = sum_of_present(space_heating, hot_water, sum_series(df, field_names=ThermalGeneratorSeries.UNDIVIDED_OUTPUTS, power_to_kw=True))
    if total is None:
        return None
    return ThermalGeneratorSeries(
        thermal_sh_in_kw=space_heating,
        thermal_dhw_in_kw=hot_water,
        thermal_total_in_kw=total,
        elec_sh_in_kw=None,
        elec_dhw_in_kw=None,
        elec_total_in_kw=None,
        is_heat_pump=False,
    )

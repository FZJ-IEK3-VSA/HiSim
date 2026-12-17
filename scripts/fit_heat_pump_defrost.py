#!/usr/bin/env python3
"""Fit the heat pump's two defrost calibration constants to the A2 and seasonal targets.

Run from the repository root::

    python scripts/fit_heat_pump_defrost.py

The two constants of :class:`hisim.components.more_advanced_heat_pump.defrost.AirSourceDefrost` are
``DEFROST_TIME_FRACTION_SCALE`` (the scale on EnergyPlus's defrost time fraction above 600 s) and
``ICE_GROWTH_COEFFICIENT_IN_KILOGRAM_PER_JOULE`` (the ice growth per joule of evaporator heat at and below 600 s).
Both are fitted to one operating point: an 8 kW air/water machine held at A2/W35 (2 °C outdoor, 84 % relative
humidity, a 35 °C outlet) must reach 0.90 of its defrost-free COP, with a tolerance of 0.02. The physical constants
of the reverse cycle then turn that duty into 4 to 7 % defrost heat over the German test reference year.

At A2 the defrost-free machine delivers ``Q`` watt for ``W = Q / COP`` watt of electricity. A defrost duty ``d`` (the
share of the time the reverse cycle runs) draws ``q`` watt out of the water circuit and uses ``w`` watt of
electricity. The target COP ratio ``R`` gives

    (1-R) Q (1-d) = d (q + R COP w)     ->     d = (1-R) Q / [(1-R) Q + q + R COP w].

The coarse mode sets ``d = scale / (1 + 0.01446 / dw)``. The fine mode grows ice at
``k dw (Q - W)`` kg/s and melts it in events of ``t_defrost`` seconds, so its duty is
``d = t_defrost / (M / (k dw (Q-W)) + t_defrost)``. Solving both for the same ``d`` gives the two constants.

The script then estimates the seasonal defrost heat share from the hourly Aachen TRY weather (the same file the
recorded twins read), weighting each hour by a linear heating load, and prints it beside the value the constants in
the code produce. Nothing is written; the constants are class constants in ``defrost.py``.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import ClassVar, Tuple

import numpy as np
import pandas as pd

from hisim.components.more_advanced_heat_pump.defrost import AirSourceDefrost, DefrostAir
from hisim.config import SizingContext
from hisim.simulationparameters import SimulationParameters
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig


class Fit:
    """The A2 operating point, the two targets and the weather file the fit is checked against."""

    #: The rating point of the target: 2 °C outdoor air, 84 % relative humidity, W35 outlet.
    OUTDOOR_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 2.0
    RELATIVE_HUMIDITY_IN_PERCENT: ClassVar[float] = 84.0
    PRESSURE_IN_PASCAL: ClassVar[float] = 101325.0
    OUTLET_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 35.0

    #: The machine the target is measured on: the 8 kW air/water unit of the recorded twins.
    RATED_THERMAL_POWER_IN_WATT: ClassVar[float] = 8000.0
    HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS: ClassVar[float] = -7.0

    #: The owner's target (decision 3 of 2026-10-21): 0.90 +/- 0.02 at A2/84 % and 4 to 7 % seasonal defrost heat.
    TARGET_COP_MULTIPLIER: ClassVar[float] = 0.89
    TARGET_DEFROST_HEAT_SHARE_IN_PERCENT: ClassVar[Tuple[float, float]] = (4.0, 7.0)

    #: The linear heating-load proxy of the seasonal estimate, in °C: the heating season's balance point and the
    #: outdoor design temperature.
    HEATING_BALANCE_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 15.0

    TRY_FILE: ClassVar[Path] = (
        Path(__file__).resolve().parents[1]
        / "hisim/inputs/weather/test-reference-years_1995-2012_1-location/data_processed/aachen_center.dat"
    )

    @classmethod
    def defrost_free_cop(cls) -> float:
        """Return the machine's calibrated Carnot-efficiency COP at A2/W35, dimensionless."""
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump").resolve(
            SizingContext(
                heating_load_in_watt=cls.RATED_THERMAL_POWER_IN_WATT,
                heating_reference_temperature_in_celsius=cls.HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS,
            )
        )
        heat_pump = MoreAdvancedHeatPumpHPLib(
            config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60)
        )
        return heat_pump.compressor_cop_at_outlet(
            source_temperature_in_celsius=cls.OUTDOOR_TEMPERATURE_IN_CELSIUS,
            outlet_temperature_in_celsius=cls.OUTLET_TEMPERATURE_IN_CELSIUS,
        )


def duty_for_cop_ratio(
    *,
    thermal_power_in_watt: float,
    cop: float,
    defrost_heat_in_watt: float,
    defrost_electrical_power_in_watt: float,
    target: float,
    frost_factor: float = 1.0,
) -> float:
    """Return the defrost duty that gives a target COP multiplier at one operating point, dimensionless.

    Args:
        thermal_power_in_watt: The defrost-free delivered heat, in W.
        cop: The defrost-free COP, dimensionless.
        defrost_heat_in_watt: Heat drawn from the water circuit by a whole defrost step, in W.
        defrost_electrical_power_in_watt: Compressor electricity of a whole defrost step, in W.
        target: The COP multiplier the defrosting machine is to reach.
        frost_factor: Average capacity/COP retention during the frosting phase (1.0 in coarse mode,
            ``1 - MAXIMUM_FROST_DERATE_DIMENSIONLESS / 2`` in fine mode).

    Returns:
        The share of the time the machine defrosts, from 0 to 1.
    """
    lost_heat_in_watt = (frost_factor - target) * thermal_power_in_watt
    penalty_in_watt = defrost_heat_in_watt + target * cop * defrost_electrical_power_in_watt
    return lost_heat_in_watt / (lost_heat_in_watt + penalty_in_watt)


def fit() -> Tuple[float, float]:
    """Return the fitted time-fraction scale and ice-growth coefficient, dimensionless and in kg/J."""
    air = DefrostAir(
        outdoor_temperature_in_celsius=Fit.OUTDOOR_TEMPERATURE_IN_CELSIUS,
        relative_humidity_in_percent=Fit.RELATIVE_HUMIDITY_IN_PERCENT,
        pressure_in_pascal=Fit.PRESSURE_IN_PASCAL,
    )
    difference_in_kg_per_kg = AirSourceDefrost.humidity_ratio_difference_in_kg_per_kg(air)
    coil_temperature_in_celsius = AirSourceDefrost.coil_temperature_in_celsius(air.outdoor_temperature_in_celsius)
    threshold_kg = AirSourceDefrost.ice_mass_threshold_in_kilogram(Fit.RATED_THERMAL_POWER_IN_WATT)
    coil_heat_in_joule = AirSourceDefrost.melt_heat_in_joule(
        ice_mass_in_kilogram=threshold_kg,
        coil_temperature_in_celsius=coil_temperature_in_celsius,
    )
    defrost_heat_in_watt, defrost_electrical_power_in_watt = AirSourceDefrost.defrost_rates_in_watt(coil_heat_in_joule=coil_heat_in_joule)
    cop = Fit.defrost_free_cop()
    duty = duty_for_cop_ratio(
        thermal_power_in_watt=Fit.RATED_THERMAL_POWER_IN_WATT,
        cop=cop,
        defrost_heat_in_watt=defrost_heat_in_watt,
        defrost_electrical_power_in_watt=defrost_electrical_power_in_watt,
        target=Fit.TARGET_COP_MULTIPLIER,
        frost_factor=1.0,
    )
    raw_fraction = 1.0 / (1.0 + AirSourceDefrost.ENERGY_PLUS_DEFROST_CONSTANT_IN_KG_PER_KG / difference_in_kg_per_kg)
    scale = duty / raw_fraction
    evaporator_heat_in_watt = Fit.RATED_THERMAL_POWER_IN_WATT * AirSourceDefrost.RATED_EVAPORATOR_HEAT_SHARE_OF_THERMAL_POWER
    cycle_in_seconds = AirSourceDefrost.DEFROST_DURATION_IN_SECONDS / duty
    growing_time_in_seconds = cycle_in_seconds - AirSourceDefrost.DEFROST_DURATION_IN_SECONDS
    growth_coefficient = threshold_kg / (
        difference_in_kg_per_kg * evaporator_heat_in_watt * growing_time_in_seconds
    )
    print("A2/84 % operating point")
    print(f"  defrost-free COP at A2/W35            {cop:.4f}")
    print(f"  coil temperature                      {coil_temperature_in_celsius:.3f} °C")
    print(f"  humidity-ratio difference             {difference_in_kg_per_kg:.8f} kg/kg")
    print(f"  melt heat of {threshold_kg:.1f} kg of ice   {coil_heat_in_joule / 1000:.1f} kJ")
    print(f"  defrost heat from the circuit         {defrost_heat_in_watt:.1f} W")
    print(f"  defrost compressor electricity        {defrost_electrical_power_in_watt:.1f} W")
    print(f"  duty for COP x{Fit.TARGET_COP_MULTIPLIER:.2f}                    {duty:.4f}")
    print(f"  defrost heat share at A2              {100 * duty * defrost_heat_in_watt / ((1 - duty) * Fit.RATED_THERMAL_POWER_IN_WATT):.2f} %")
    print("Fitted constants")
    print(f"  DEFROST_TIME_FRACTION_SCALE           {scale:.4f}  (in code: {AirSourceDefrost.DEFROST_TIME_FRACTION_SCALE})")
    print(f"  ICE_GROWTH_COEFFICIENT [kg/J]         {growth_coefficient:.6e}  (in code: {AirSourceDefrost.ICE_GROWTH_COEFFICIENT_IN_KILOGRAM_PER_JOULE})")
    return scale, growth_coefficient


def seasonal_share(scale: float) -> float:
    """Return the estimated defrost heat share of a German TRY heating season, in %."""
    raw = pd.read_csv(Fit.TRY_FILE, sep=r"\s+", skiprows=list(range(0, 31)))
    temperature_in_celsius = raw["t"].to_numpy(dtype=float)
    humidity_in_percent = raw["RF"].to_numpy(dtype=float)
    pressure_in_pascal = raw["p"].to_numpy(dtype=float) * 100.0
    load = np.maximum(0.0, Fit.HEATING_BALANCE_TEMPERATURE_IN_CELSIUS - temperature_in_celsius)
    defrost_heat_in_watt = np.zeros(len(raw))
    delivered_heat_in_watt = np.zeros(len(raw))
    threshold_kg = AirSourceDefrost.ice_mass_threshold_in_kilogram(Fit.RATED_THERMAL_POWER_IN_WATT)
    for index, (temperature, humidity, pressure, weight) in enumerate(
        zip(temperature_in_celsius, humidity_in_percent, pressure_in_pascal, load)
    ):
        if weight <= 0.0:
            continue
        air = DefrostAir(temperature, humidity, pressure)
        difference_in_kg_per_kg = AirSourceDefrost.humidity_ratio_difference_in_kg_per_kg(air)
        if difference_in_kg_per_kg <= 0.0:
            delivered_heat_in_watt[index] = weight * Fit.RATED_THERMAL_POWER_IN_WATT
            continue
        raw_fraction = AirSourceDefrost.defrost_time_fraction(
            humidity_ratio_difference_in_kg_per_kg=difference_in_kg_per_kg,
            outdoor_temperature_in_celsius=temperature,
        )
        fraction = min(raw_fraction * (scale / AirSourceDefrost.DEFROST_TIME_FRACTION_SCALE), 1.0)
        coil_temperature_in_celsius = AirSourceDefrost.coil_temperature_in_celsius(temperature)
        coil_heat_in_joule = AirSourceDefrost.melt_heat_in_joule(
            ice_mass_in_kilogram=threshold_kg,
            coil_temperature_in_celsius=coil_temperature_in_celsius,
        )
        heat_from_circuit_in_watt, _ = AirSourceDefrost.defrost_rates_in_watt(coil_heat_in_joule=coil_heat_in_joule)
        defrost_heat_in_watt[index] = weight * fraction * heat_from_circuit_in_watt
        delivered_heat_in_watt[index] = weight * (1.0 - fraction) * Fit.RATED_THERMAL_POWER_IN_WATT
    share = 100.0 * defrost_heat_in_watt.sum() / (delivered_heat_in_watt.sum() - defrost_heat_in_watt.sum())
    print("Seasonal proxy on the Aachen TRY (hourly, linear 15 °C balance-point proxy, constant rated capacity)")
    lower, upper = Fit.TARGET_DEFROST_HEAT_SHARE_IN_PERCENT
    print(
        f"  proxy defrost heat share              {share:.2f} %  "
        f"(full-year simulation target {lower:.0f} to {upper:.0f} %; verified by tests/test_heat_pump_defrost_season.py)"
    )
    return float(share)


def main() -> None:
    """Print the A2 fit and the seasonal proxy estimate; refuse non-positive constants."""
    scale, growth_coefficient = fit()
    share = seasonal_share(scale)
    if not math.isfinite(scale) or not math.isfinite(growth_coefficient) or scale <= 0.0 or growth_coefficient <= 0.0:
        raise ValueError("The fit produced a non-positive constant.")
    if not 0.0 < share < 100.0:
        raise ValueError(f"The seasonal proxy share {share:.2f} % is out of bounds.")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Fit the heat pump's two defrost calibration constants to the A2 target and check the seasonal share.

Run from the repository root::

    python scripts/fit_heat_pump_defrost.py

The two constants of :class:`hisim.components.more_advanced_heat_pump.defrost.AirSourceDefrost` are
``DEFROST_TIME_FRACTION_SCALE`` (the scale on EnergyPlus's defrost time fraction above the part-load threshold,
``SimulationParameters.part_load_above_seconds``, 600 s by default) and ``ICE_GROWTH_COEFFICIENT_IN_KILOGRAM_PER_JOULE``
(the ice growth per joule of evaporator heat at and below it). Both are fitted to one operating point: an 8 kW
air/water machine held at A2/W35 (2 °C outdoor, 84 % relative humidity, a 35 °C outlet) must reach 0.90 of its
defrost-free COP (spec decision 3, owner decision D5 of 2026-12-14). The physical constants of the reverse cycle then
turn that duty into a defrost heat share over the German test reference year, which the script prints as a check.

At A2 the defrost-free machine delivers ``Q`` watt for ``W = Q / COP`` watt of electricity. While frost grows the
heating share runs at the average frost factor ``phi = 1 - MAXIMUM_FROST_DERATE / 2`` on capacity and COP, which
leaves its electricity at ``W``. A defrost duty ``d`` (the share of the running time the reverse cycle runs) draws ``q``
watt out of the water circuit and uses ``w`` watt of electricity. The target COP ratio ``R`` of the net heat over the
electricity gives

    (phi - R) Q (1-d) = d (q + R COP w)     ->     d = (phi - R) Q / [(phi - R) Q + q + R COP w].

Both modes couple the frost to the heat the evaporator takes from the air (owner decision of 2026-12-15), at A2 and
full load ``Q_evap = phi Q - W``: the heating share delivers ``phi Q`` for the unchanged ``W``. The target is a full-load
rating point, so the fit runs at full load. The coarse mode sets ``d = scale / (1 + 0.01446 / (dw L))`` with the load
``L = Q_evap / Q_evap,rated``. The fine mode grows ice at ``k dw Q_evap`` kg/s and melts the threshold mass ``M`` in
events of ``t_defrost`` seconds, so its duty is ``d = t_defrost / (M / (k dw Q_evap) + t_defrost)``. Solving both for
the same ``d`` gives the two constants; both modes apply ``phi`` (the fine mode as the mean of its linear derate over a
build-up), so both land on ``R``.

Nothing is written; the constants are class constants in ``defrost.py``, and ``tests/test_heat_pump_defrost.py`` runs
:func:`fit` and compares.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import ClassVar, NamedTuple, Tuple

import numpy as np
import pandas as pd

from hisim.components.more_advanced_heat_pump.defrost import AirSourceDefrost, DefrostAir
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig
from hisim.config import SizingContext
from hisim.simulationparameters import SimulationParameters


class Fit:
    """The A2 operating point, the target and the weather file the fit is checked against."""

    #: The rating point of the target: 2 °C outdoor air, 84 % relative humidity, W35 outlet.
    OUTDOOR_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 2.0
    RELATIVE_HUMIDITY_IN_PERCENT: ClassVar[float] = AirSourceDefrost.DESIGN_RELATIVE_HUMIDITY_IN_PERCENT
    PRESSURE_IN_PASCAL: ClassVar[float] = AirSourceDefrost.STANDARD_ATMOSPHERIC_PRESSURE_IN_PASCAL
    OUTLET_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 35.0

    #: The machine the target is measured on: an 8 kW air/water unit sized at -7 °C. The constants do not depend on
    #: the size: the threshold ice mass and the evaporator heat both scale with the rated power.
    RATED_THERMAL_POWER_IN_WATT: ClassVar[float] = 8000.0
    HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS: ClassVar[float] = -7.0

    #: The target of spec decision 3 (A2 about x0.90 of the defrost-free COP; owner decision D5 of 2026-12-14).
    TARGET_COP_MULTIPLIER: ClassVar[float] = 0.90
    #: Historical field-study defrost heat share range (pre-decision-19 reference); owner decision 19 of 2026-12-18
    #: evaluates the simulated full year on +5..+8 % SH electricity and ~6 % defrost share in frost hours.
    TARGET_DEFROST_HEAT_SHARE_IN_PERCENT: ClassVar[Tuple[float, float]] = (4.0, 7.0)

    #: The balance point of the linear heating-load proxy of the seasonal estimate, in °C.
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


class FittedDefrost(NamedTuple):
    """The fitted constants and the A2 numbers they rest on."""

    defrost_time_fraction_scale: float
    ice_growth_coefficient_in_kilogram_per_joule: float
    duty: float
    defrost_heat_in_watt: float
    defrost_electrical_power_in_watt: float


def duty_for_cop_ratio(
    *,
    thermal_power_in_watt: float,
    cop: float,
    defrost_heat_in_watt: float,
    defrost_electrical_power_in_watt: float,
    frost_factor: float,
    target: float,
) -> float:
    """Return the defrost duty that gives a target COP multiplier at one operating point, dimensionless.

    For example, 8,000 W at a COP of 3.71, a defrost drawing 4,787 W and 738 W, a frost factor of 0.99 and a target of
    0.90 give a duty of 0.0903.

    Args:
        thermal_power_in_watt: The defrost-free delivered heat, in W.
        cop: The defrost-free COP, dimensionless.
        defrost_heat_in_watt: Heat drawn from the water circuit by a whole defrost step, in W.
        defrost_electrical_power_in_watt: Compressor electricity of a whole defrost step, in W.
        frost_factor: The average capacity and COP factor of the heating share while frost grows, dimensionless.
        target: The COP multiplier the defrosting machine is to reach, net heat over electricity.

    Returns:
        The share of the running time the machine defrosts, from 0 to 1.

    Raises:
        ValueError: If the target is not below the frost factor, so no duty can reach it.
    """
    if not target < frost_factor:
        raise ValueError(f"A COP multiplier of {target!r} needs a frost factor above it, got {frost_factor!r}.")
    lost_heat_in_watt = (frost_factor - target) * thermal_power_in_watt
    penalty_in_watt = defrost_heat_in_watt + target * cop * defrost_electrical_power_in_watt
    return lost_heat_in_watt / (lost_heat_in_watt + penalty_in_watt)


def fit(verbose: bool = False) -> FittedDefrost:
    """Return the fitted time-fraction scale and ice-growth coefficient with the A2 numbers they rest on.

    Args:
        verbose: Whether to print the A2 operating point and the constants.

    Returns:
        The two constants, the duty and the defrost rates at A2.
    """
    model = AirSourceDefrost.for_rated_thermal_power(Fit.RATED_THERMAL_POWER_IN_WATT)
    frost = model.frost_conditions(
        DefrostAir(
            outdoor_temperature_in_celsius=Fit.OUTDOOR_TEMPERATURE_IN_CELSIUS,
            relative_humidity_in_percent=Fit.RELATIVE_HUMIDITY_IN_PERCENT,
            pressure_in_pascal=Fit.PRESSURE_IN_PASCAL,
        )
    )
    difference_in_kg_per_kg = frost.humidity_ratio_difference_in_kg_per_kg
    coil_heat_in_joule = model.melt_heat_in_joule(
        ice_mass_in_kilogram=model.ice_mass_threshold_in_kilogram,
        coil_temperature_in_celsius=frost.coil_temperature_in_celsius,
    )
    defrost_heat_in_watt, defrost_electrical_power_in_watt = model.defrost_rates_in_watt(coil_heat_in_joule=coil_heat_in_joule)
    cop = Fit.defrost_free_cop()
    frost_factor = model.average_frost_factor(difference_in_kg_per_kg)
    duty = duty_for_cop_ratio(
        thermal_power_in_watt=Fit.RATED_THERMAL_POWER_IN_WATT,
        cop=cop,
        defrost_heat_in_watt=defrost_heat_in_watt,
        defrost_electrical_power_in_watt=defrost_electrical_power_in_watt,
        frost_factor=frost_factor,
        target=Fit.TARGET_COP_MULTIPLIER,
    )
    # The full-load evaporator heat of the frosting machine, which both modes couple the frost to.
    evaporator_heat_in_watt = frost_factor * Fit.RATED_THERMAL_POWER_IN_WATT - Fit.RATED_THERMAL_POWER_IN_WATT / cop
    evaporator_load_ratio = evaporator_heat_in_watt / model.rated_evaporator_heat_in_watt
    raw_fraction = 1.0 / (
        1.0 + AirSourceDefrost.ENERGY_PLUS_DEFROST_CONSTANT_IN_KG_PER_KG / (difference_in_kg_per_kg * evaporator_load_ratio)
    )
    scale = duty / raw_fraction
    growing_time_in_seconds = AirSourceDefrost.DEFROST_DURATION_IN_SECONDS * (1.0 - duty) / duty
    growth_coefficient = model.ice_mass_threshold_in_kilogram / (difference_in_kg_per_kg * evaporator_heat_in_watt * growing_time_in_seconds)
    if verbose:
        print("A2/84 % operating point")
        print(f"  defrost-free COP at A2/W35            {cop:.4f}")
        print(f"  coil temperature                      {frost.coil_temperature_in_celsius:.3f} °C")
        print(f"  humidity-ratio difference             {difference_in_kg_per_kg:.8f} kg/kg")
        print(f"  reverse-cycle COP                     {AirSourceDefrost.reverse_cycle_cop():.4f}")
        print(f"  evaporator heat at full load          {evaporator_heat_in_watt:.1f} W  (load {evaporator_load_ratio:.4f})")
        print(f"  melt heat of {model.ice_mass_threshold_in_kilogram:.1f} kg of ice          {coil_heat_in_joule / 1000:.1f} kJ")
        print(f"  defrost heat from the circuit         {defrost_heat_in_watt:.1f} W")
        print(f"  defrost compressor electricity        {defrost_electrical_power_in_watt:.1f} W")
        print(f"  duty for a COP multiplier of {Fit.TARGET_COP_MULTIPLIER:.2f}     {duty:.4f}")
        print("Fitted constants")
        print(f"  DEFROST_TIME_FRACTION_SCALE           {scale:.4f}  (in code: {AirSourceDefrost.DEFROST_TIME_FRACTION_SCALE})")
        print(
            f"  ICE_GROWTH_COEFFICIENT [kg/J]         {growth_coefficient:.4e}  "
            f"(in code: {AirSourceDefrost.ICE_GROWTH_COEFFICIENT_IN_KILOGRAM_PER_JOULE})"
        )
    return FittedDefrost(scale, growth_coefficient, duty, defrost_heat_in_watt, defrost_electrical_power_in_watt)


def seasonal_share(verbose: bool = False) -> float:
    """Return the estimated defrost heat share of a German TRY heating season at the code's constants, in % of the delivered heat.

    Every hour of the Aachen TRY weighs by a linear heating load, ``max(0, 15 °C - T)`` in K, and the machine runs at
    its rated evaporator load whenever it runs. In both sums the weight
    multiplies a power in W: the defrost heat drawn from the circuit over the defrost share, and the heat delivered over
    the rest, ``(1 - f)`` times the rated power in frosty hours and the whole rated power in the others.

    Args:
        verbose: Whether to print the estimate.

    Returns:
        The defrost heat over the delivered heat, in %.
    """
    model = AirSourceDefrost.for_rated_thermal_power(Fit.RATED_THERMAL_POWER_IN_WATT)
    raw = pd.read_csv(Fit.TRY_FILE, sep=r"\s+", skiprows=list(range(31)))
    temperature_in_celsius = raw["t"].to_numpy(dtype=float)
    humidity_in_percent = raw["RF"].to_numpy(dtype=float)
    pressure_in_pascal = raw["p"].to_numpy(dtype=float) * 100.0
    load_in_kelvin = np.maximum(0.0, Fit.HEATING_BALANCE_TEMPERATURE_IN_CELSIUS - temperature_in_celsius)
    defrost_heat = np.zeros(len(raw))
    delivered_heat = np.zeros(len(raw))
    for index, (temperature, humidity, pressure, weight) in enumerate(
        zip(temperature_in_celsius, humidity_in_percent, pressure_in_pascal, load_in_kelvin, strict=True)
    ):
        if weight <= 0.0:
            continue
        frost = model.frost_conditions(DefrostAir(temperature, humidity, pressure))
        fraction = model.defrost_time_fraction(
            humidity_ratio_difference_in_kg_per_kg=frost.humidity_ratio_difference_in_kg_per_kg,
            outdoor_temperature_in_celsius=frost.outdoor_temperature_in_celsius,
            evaporator_load_ratio=1.0,
        )
        if fraction > 0.0:
            coil_heat_in_joule = model.melt_heat_in_joule(
                ice_mass_in_kilogram=model.ice_mass_threshold_in_kilogram,
                coil_temperature_in_celsius=frost.coil_temperature_in_celsius,
            )
            heat_from_circuit_in_watt, _ = model.defrost_rates_in_watt(coil_heat_in_joule=coil_heat_in_joule)
            defrost_heat[index] = weight * fraction * heat_from_circuit_in_watt
        delivered_heat[index] = weight * (1.0 - fraction) * Fit.RATED_THERMAL_POWER_IN_WATT
    share = 100.0 * float(defrost_heat.sum()) / float(delivered_heat.sum())
    if verbose:
        lower, upper = Fit.TARGET_DEFROST_HEAT_SHARE_IN_PERCENT
        print("Seasonal estimate on the Aachen TRY (hourly, load-weighted, at the rated power)")
        print(
            f"  defrost heat share                    {share:.2f} %  "
            f"(field-study reference {lower:.0f} to {upper:.0f} %; see decision 19 for simulated frost-hour targets)"
        )
    return share


def main() -> None:
    """Print the A2 fit and the seasonal estimate; refuse a non-positive constant."""
    fitted = fit(verbose=True)
    seasonal_share(verbose=True)
    constants = (fitted.defrost_time_fraction_scale, fitted.ice_growth_coefficient_in_kilogram_per_joule)
    if not all(math.isfinite(value) and value > 0.0 for value in constants):
        raise ValueError("The fit produced a non-positive constant.")


if __name__ == "__main__":
    main()

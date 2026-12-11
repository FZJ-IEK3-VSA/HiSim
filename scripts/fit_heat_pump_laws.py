#!/usr/bin/env python3
"""Fit the heat pump's interim capacity and cooling EER laws to the data in ``scripts/heat_pump_laws/``.

The raw Keymark certificate exports behind the heat-pump rework live on the owner's machine, outside this
repository. This script fits the interim laws to what is committed here instead:

* ``datasheet_capacities.csv``: the certified W35 capacities at two or three source temperatures of seven
  air/water units, cited in ``roadmap/heat_pump_model_rework_spec.md`` §1 and
  ``roadmap/heat_pump_modulation_spec.md`` §4.4. Their median relative slope gives the air machine's
  source-temperature slope.
* ``en14511_capacity_planes.csv``: 505 per-model fits of EN 14511 capacity tables, extracted from the
  hplib 1.9 database shipped with the former dependency. The median relative outlet slope of the air/water
  units and both slopes of the brine/water units are the law's remaining coefficients. The air units'
  source slope is deliberately not used: those planes are fitted to part-load data and fall towards warm
  air, the inverted surface this work replaces.
* ``keymark_cooling_eer.csv``: 554 EER values of 37 reversible air/water units, extracted from the same
  database's cooling planes at 25 to 40 °C outdoors and 7 to 18 °C chilled-water outlet. Their medians at
  the four EN 14511 cooling points A27/W7, A27/W18, A35/W7 and A35/W18 fit the Carnot-efficiency EER.

The fit is an interim (bead for the raw Keymark tables in ``/out/NEW_BEADS.md``). Run without arguments to
print the coefficients and the verification at the bivalent point; run with ``--check`` to assert that the
committed constants in ``hisim.components.more_advanced_heat_pump.carnot_cop`` still are this fit.
"""
from __future__ import annotations

import argparse
import csv
import math
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from scipy.optimize import least_squares

DATA = Path(__file__).resolve().parent / "heat_pump_laws"

#: The four EN 14511 cooling rating points the EER law is fitted at: (outdoor °C, water outlet °C).
COOLING_POINTS: Tuple[Tuple[float, float], ...] = ((27.0, 7.0), (27.0, 18.0), (35.0, 7.0), (35.0, 18.0))

#: The bivalent point of the air/water rating, A-7/W35, and the certificate-derived median capacity there
#: relative to the machine's rated output at A-7/W52. hplib's Generic fit gives 13.2 kW there for an 8 kW
#: machine and lies +49 % above the certificates (spec §1), so the certificates give 13.2 / 1.49 = 8.86 kW.
HPLIB_BIVALENT_CAPACITY_IN_WATT = 13200.0
HPLIB_BIVALENT_ERROR = 0.49
BIVALENT_RATED_CAPACITY_IN_WATT = 8000.0

#: The smallest lift the EER law is evaluated at, in K: the A27/W18 point's 9 K, rounded down to the
#: next whole 5 K so that days colder than the chilled water cannot make the EER grow without bound.
MINIMAL_COOLING_LIFT_IN_KELVIN = 5.0

ZERO_CELSIUS_IN_KELVIN = 273.15


def read_csv(name: str) -> List[Dict[str, str]]:
    """Return one committed data file as a list of its rows."""
    with (DATA / name).open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def air_source_slope_per_kelvin() -> float:
    """Return the median relative capacity slope in warm air, in 1/K, from the cited datasheet points."""
    by_model: Dict[str, List[Tuple[float, float]]] = defaultdict(list)
    for row in read_csv("datasheet_capacities.csv"):
        by_model[row["model"]].append(
            (float(row["source_temperature_in_celsius"]), float(row["thermal_power_in_watt"]))
        )
    slopes: List[float] = []
    for points in by_model.values():
        points.sort()
        mean_source = sum(source for source, _power in points) / len(points)
        mean_power = sum(power for _source, power in points) / len(points)
        slope_in_watt_per_kelvin = sum(
            (source - mean_source) * (power - mean_power) for source, power in points
        ) / sum((source - mean_source) ** 2 for source, _power in points)
        slopes.append(slope_in_watt_per_kelvin / points[-1][1])
    return statistics.median(slopes)


def plane_slopes_per_kelvin() -> Dict[str, Tuple[float, float]]:
    """Return the median (source, outlet) relative slopes, in 1/K, per source type of the capacity planes."""
    by_type: Dict[str, Tuple[List[float], List[float]]] = defaultdict(lambda: ([], []))
    for row in read_csv("en14511_capacity_planes.csv"):
        source, outlet = by_type[row["source_type"]]
        source.append(float(row["relative_source_slope_per_kelvin"]))
        outlet.append(float(row["relative_outlet_slope_per_kelvin"]))
    return {
        source_type: (statistics.median(sources), statistics.median(outlets))
        for source_type, (sources, outlets) in by_type.items()
    }


def cooling_medians() -> List[Tuple[float, float, float]]:
    """Return the median EER of the cooling population at each of the four EN 14511 cooling points."""
    by_point: Dict[Tuple[float, float], List[float]] = defaultdict(list)
    for row in read_csv("keymark_cooling_eer.csv"):
        point = (float(row["outdoor_temperature_in_celsius"]), float(row["outlet_temperature_in_celsius"]))
        by_point[point].append(float(row["energy_efficiency_ratio"]))
    return [(outdoor, outlet, statistics.median(by_point[(outdoor, outlet)])) for outdoor, outlet in COOLING_POINTS]


def eer_at(parameters: Sequence[float], outdoor: float, outlet: float) -> float:
    """Return the Carnot-efficiency EER at one cooling point, dimensionless."""
    eta, offset_in_kelvin = parameters
    lift_in_kelvin = max(outdoor - outlet, MINIMAL_COOLING_LIFT_IN_KELVIN)
    return eta * (outlet + ZERO_CELSIUS_IN_KELVIN) / (lift_in_kelvin + offset_in_kelvin)


def cooling_fit() -> Tuple[float, float, float]:
    """Return (eta, temperature offset in K, largest relative error) of the EER fit at its four points."""
    points = cooling_medians()

    def residuals(parameters: Sequence[float]) -> List[float]:
        """Return the relative error of the law at each of the four points."""
        return [eer_at(parameters, outdoor, outlet) / eer - 1.0 for outdoor, outlet, eer in points]

    fit = least_squares(residuals, [0.6, 20.0], bounds=([0.01, 0.1], [3.0, 100.0]))
    return float(fit.x[0]), float(fit.x[1]), max(abs(error) for error in residuals(fit.x))


def fitted_coefficients() -> Dict[str, float]:
    """Return the fitted coefficients with their rounded, committed values and the verification numbers."""
    slopes = plane_slopes_per_kelvin()
    eta, offset, eer_error = cooling_fit()
    certificate_relative_capacity = (
        HPLIB_BIVALENT_CAPACITY_IN_WATT / (1.0 + HPLIB_BIVALENT_ERROR) / BIVALENT_RATED_CAPACITY_IN_WATT
    )
    relative_at_bivalent_point = 1.0 + slopes["air"][1] * (35.0 - 52.0)
    return {
        "air_source_slope_per_kelvin": round(air_source_slope_per_kelvin(), 4),
        "air_outlet_slope_per_kelvin": round(slopes["air"][1], 5),
        "brine_source_slope_per_kelvin": round(slopes["brine"][0], 5),
        "brine_outlet_slope_per_kelvin": round(slopes["brine"][1], 5),
        "cooling_carnot_efficiency": round(eta, 3),
        "cooling_temperature_offset_in_kelvin": round(offset, 2),
        "cooling_largest_relative_error": eer_error,
        "certificate_relative_capacity_at_bivalent_point": certificate_relative_capacity,
        "fitted_relative_capacity_at_bivalent_point": relative_at_bivalent_point,
        "bivalent_point_relative_error": relative_at_bivalent_point / certificate_relative_capacity - 1.0,
    }


def check_committed(fit: Dict[str, float]) -> None:
    """Assert that the constants the heat pump runs with are the ones this script fits."""
    from hisim.components.more_advanced_heat_pump.carnot_cop import (  # pylint: disable=import-outside-toplevel
        CarnotEfficiencyEer,
        RelativeCapacityLaw,
    )

    expected = {
        RelativeCapacityLaw.SOURCE_SLOPE_PER_KELVIN["air"]: fit["air_source_slope_per_kelvin"],
        RelativeCapacityLaw.OUTLET_SLOPE_PER_KELVIN["air"]: fit["air_outlet_slope_per_kelvin"],
        RelativeCapacityLaw.SOURCE_SLOPE_PER_KELVIN["brine"]: fit["brine_source_slope_per_kelvin"],
        RelativeCapacityLaw.OUTLET_SLOPE_PER_KELVIN["brine"]: fit["brine_outlet_slope_per_kelvin"],
        CarnotEfficiencyEer.CARNOT_EFFICIENCY: fit["cooling_carnot_efficiency"],
        CarnotEfficiencyEer.TEMPERATURE_OFFSET_IN_KELVIN: fit["cooling_temperature_offset_in_kelvin"],
    }
    for committed, fitted in expected.items():
        if not math.isclose(committed, fitted, abs_tol=1e-9):
            raise SystemExit(f"the committed coefficient {committed} is not the fitted {fitted}")
    print("The committed heat pump laws are this script's fit.")


def main() -> None:
    """Print the fit and the verification at the bivalent point, or check the committed constants."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="assert that the committed constants are this fit")
    arguments = parser.parse_args()
    fit = fitted_coefficients()
    if arguments.check:
        check_committed(fit)
        return
    for name, value in fit.items():
        print(f"{name}: {value:.6g}")
    points = cooling_medians()
    for outdoor, outlet, eer in points:
        fitted_eer = eer_at(
            (fit["cooling_carnot_efficiency"], fit["cooling_temperature_offset_in_kelvin"]), outdoor, outlet
        )
        print(f"A{outdoor:g}/W{outlet:g}: certificate {eer:.3f}, law {fitted_eer:.3f} ({fitted_eer / eer - 1:+.1%})")


if __name__ == "__main__":
    main()

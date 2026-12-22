"""Calculate Opex and Capex for each component."""

import os
from typing import List, Dict, Union, Optional, Any, Mapping
from dataclasses import asdict
import pandas as pd

from hisim import log
from hisim.simulationparameters import SimulationParameters
from hisim.component_wrapper import ComponentWrapper
from hisim.component import OpexCostDataClass, CapexCostDataClass
from hisim.components.electricity_meter import ElectricityMeter
from hisim.components.gas_meter import GasMeter
from hisim.components.fuel_meter import FuelMeter
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.components.simple_heat_source import SimpleHeatSource


def prepare_row_for_writing_to_table(
    row_name: str, dict_with_values: Mapping[str, Union[float, str, None]]
) -> List[Union[str, float, None]]:
    """Write row to table."""
    value_list = list(dict_with_values.values())
    return [row_name] + value_list


def opex_calculation(
    components: List[ComponentWrapper],
    all_outputs: List[Any],
    postprocessing_results: pd.DataFrame,
    simulation_parameters: SimulationParameters,
    building_objects_in_district_list: list[str],
) -> List[List[Union[str, float, None]]]:
    """Loops over all components and calls opex cost calculation."""
    headline: List[Union[str, float, None]] = [
        "Component",
        "Total energy consumption [kWh]",
        "CO2-emissions of energy consumption [kg]",
        "Costs of energy consumption [EUR]",
        "Maintenance costs for simulated period [EUR]",
    ]

    opex_rows: List[List[Union[str, float, None]]] = []

    total_summary: Dict[str, Dict[str, float]] = {
        "all_components": {
            "consumption_in_kwh": 0.0,
            "co2_emissions_in_kg": 0.0,
            "energy_cost_in_euro": 0.0,
            "maintenance_in_euro": 0.0,
        },
        "without_hp": {
            "consumption_in_kwh": 0.0,
            "co2_emissions_in_kg": 0.0,
            "energy_cost_in_euro": 0.0,
            "maintenance_in_euro": 0.0,
        },
    }

    for building_object in building_objects_in_district_list:
        totals_per_building: Dict[str, Dict[str, float]] = {
            "all_components": {
                "consumption_in_kwh": 0.0,
                "co2_emissions_in_kg": 0.0,
                "energy_cost_in_euro": 0.0,
                "maintenance_in_euro": 0.0,
            },
            "without_hp": {
                "consumption_in_kwh": 0.0,
                "co2_emissions_in_kg": 0.0,
                "energy_cost_in_euro": 0.0,
                "maintenance_in_euro": 0.0,
            },
        }

        meter_rows: List[List[Union[str, float, None]]] = []
        for component in components:
            component_unwrapped = component.my_component

            # The building a component belongs to is read from its structured identity instead of
            # being guessed from a substring of its runtime name.
            if building_object == component_unwrapped.component_id.building_label:
                opex: OpexCostDataClass = component_unwrapped.get_cost_opex(
                    all_outputs=all_outputs,
                    postprocessing_results=postprocessing_results,
                )
                # filter out none type values
                if any(v is None for v in asdict(opex).values()):
                    log.debug(
                        f"Component {component_unwrapped.component_name} has None opex value and will therefore be skipped."
                    )
                    log.debug(str(opex))
                    continue

                energy_consumption_in_kwh = round(opex.total_consumption_in_kwh, 2)
                co2_in_kg = round(opex.co2_footprint_in_kg, 2)
                energy_costs_in_euro = round(opex.opex_energy_cost_in_euro, 2)
                maintenance_in_euro = round(opex.opex_maintenance_cost_in_euro, 2)

                # Classify component once — both checks depend only on component_unwrapped,
                # not on group, so they need not be re-evaluated inside the loop below.
                is_heat_pump = isinstance(
                    component_unwrapped,
                    (MoreAdvancedHeatPumpHPLib, SimpleHeatSource),
                )
                is_meter = isinstance(
                    component_unwrapped,
                    (ElectricityMeter, GasMeter, FuelMeter, L2GenericEnergyManagementSystem),
                )

                # Add to total and subtotal
                for group in ["all_components", "without_hp"]:
                    # Skip heat pumps for "without_hp"
                    if group == "without_hp" and is_heat_pump:
                        continue

                    # Skip meter values because these have the other consumptions already integrated
                    if is_meter:
                        continue

                    # Add values to the appropriate group
                    totals_per_building[group]["consumption_in_kwh"] += energy_consumption_in_kwh
                    totals_per_building[group]["co2_emissions_in_kg"] += co2_in_kg
                    totals_per_building[group]["energy_cost_in_euro"] += energy_costs_in_euro
                    totals_per_building[group]["maintenance_in_euro"] += maintenance_in_euro

                # Write component opex values to table
                component_row: List[Union[str, float, None]] = [
                    component_unwrapped.component_name,
                    energy_consumption_in_kwh,
                    co2_in_kg,
                    energy_costs_in_euro,
                    maintenance_in_euro,
                ]

                if not is_meter:
                    opex_rows.append(component_row)
                else:
                    meter_rows.append(component_row)

        if simulation_parameters.multiple_buildings:
            # Insert subtotal rows per building

            only_heatpump_dict: Dict[str, Optional[float]] = {
                k: (
                    round(totals_per_building["all_components"][k] - totals_per_building["without_hp"].get(k, 0), 2)
                    if isinstance(totals_per_building["all_components"][k], (int, float))
                    else None
                )
                for k in totals_per_building["all_components"]
            }
            opex_rows.extend(
                [
                    prepare_row_for_writing_to_table(
                        row_name=f"{building_object}_Total_without_heatpump",
                        dict_with_values=totals_per_building["without_hp"],
                    ),
                    prepare_row_for_writing_to_table(
                        row_name=f"{building_object}_Total_only_heatpump", dict_with_values=only_heatpump_dict
                    ),
                ]
            )
            # Total values per building
            opex_rows.extend(
                [
                    [None] * len(headline),
                    prepare_row_for_writing_to_table(
                        row_name=f"{building_object}_Total", dict_with_values=totals_per_building["all_components"]
                    ),
                ]
            )
            # Add meter values at the end
            for meter_row in meter_rows:
                opex_rows.extend([meter_row])

        # Summarize total values
        # Opex values are strictly float (None entries are filtered out above),
        # so no defensive isinstance checks are needed here.
        for group in total_summary:  # pylint: disable=consider-using-dict-items
            for key in total_summary[group]:
                value = round(totals_per_building[group][key], 2)
                total_summary[group][key] += value

    # Final total rows

    only_heatpump_dict = {
        k: (
            round(total_summary["all_components"][k] - total_summary["without_hp"].get(k, 0), 2)
            if isinstance(total_summary["all_components"][k], (int, float))
            else None
        )
        for k in total_summary["all_components"]
    }

    opex_rows.extend(
        [
            [None] * len(headline),
            prepare_row_for_writing_to_table(
                row_name="Total_without_heatpump", dict_with_values=total_summary["without_hp"]
            ),
            prepare_row_for_writing_to_table(row_name="Total_only_heatpump", dict_with_values=only_heatpump_dict),
        ]
    )
    # Total values
    opex_rows.extend(
        [
            [None] * len(headline),
            prepare_row_for_writing_to_table(row_name="Total", dict_with_values=total_summary["all_components"]),
        ]
    )

    # Add meter values at the end
    opex_rows.extend([[None] * len(headline)])
    for meter_row in meter_rows:
        opex_rows.extend([meter_row])

    # Export to CSV
    pathname = os.path.join(simulation_parameters.result_directory, "operational_costs_co2_footprint.csv")
    opex_df = pd.DataFrame(opex_rows, columns=headline)
    opex_df.to_csv(pathname, index=False, header=True, encoding="utf8", sep=";")

    return [headline] + opex_rows


def _accumulate_capex(target: Dict[str, Optional[float]], key: str, amount: float) -> None:
    """Add ``amount`` to ``target[key]``, failing loudly if the current total is ``None``.

    The capex summary dictionaries mix always-float keys (investment_in_euro,
    co2_in_kg, ...) with always-None keys (subsidy, lifetime_in_years) under a
    shared ``Optional[float]`` annotation. Accumulation only ever targets the
    float keys, so a ``None`` value here signals a broken invariant; raise
    instead of silently attempting ``None + amount`` (which would raise a
    confusing ``TypeError``).

    ``amount`` is unit-polymorphic: its physical unit is determined by ``key``.
    Cost keys (investment_in_euro, rest_investment_in_euro,
    investment_for_simulated_period_in_euro,
    rest_investment_for_simulated_period_in_euro) carry EUR, while CO2 keys
    (co2_in_kg, co2_for_simulated_period_in_kg) carry kg. Callers must pass an
    ``amount`` whose unit matches the unit encoded in ``key``; a unit-specific
    parameter name is not possible without splitting this generic accumulator
    by unit.
    """
    current = target[key]
    if current is None:
        raise ValueError(f"Cannot accumulate capex value for key '{key}': current total is None.")
    target[key] = current + amount


def _capex_only_heatpump(
    all_components: Mapping[str, Optional[float]], without_hp: Mapping[str, Optional[float]]
) -> Dict[str, Optional[float]]:
    """Compute heat-pump-only capex totals (``all_components`` minus ``without_hp``).

    Both mappings share the same keys and the same per-key None/float pattern, so
    a mismatch (one value ``None`` and the other a number) signals a broken
    invariant and is reported loudly instead of being silently coerced.
    """
    only_heatpump: Dict[str, Optional[float]] = {}
    for key in all_components:
        all_value = all_components[key]
        without_value = without_hp[key]
        if all_value is None and without_value is None:
            only_heatpump[key] = None
        elif isinstance(all_value, (int, float)) and isinstance(without_value, (int, float)):
            only_heatpump[key] = round(all_value - without_value, 2)
        else:
            raise ValueError(
                f"Inconsistent capex totals for '{key}': "
                f"all_components={all_value!r}, without_hp={without_value!r}."
            )
    return only_heatpump


def capex_calculation(
    components: List[ComponentWrapper],
    simulation_parameters: SimulationParameters,
    building_objects_in_district_list: list[str],
) -> List[List[Union[str, float, None]]]:
    """Loops over all components and returns capex summary table."""

    headline: List[Union[str, float, None]] = [
        "Component",
        "Investment [EUR]",
        "Device CO2-footprint [kg]",
        "Subsidy as percentage of investment [-]",
        "Rest-Investment [EUR]",
        "Lifetime [Years]",
        "Investment for simulated period [EUR]",
        "Rest-Investment for simulated period [EUR]",
        "Device CO2-footprint for simulated period [kg]",
    ]

    capex_rows: List[List[Union[str, float, None]]] = []

    total_summary: Dict[str, Dict[str, Optional[float]]] = {
        "all_components": {
            "investment_in_euro": 0.0,
            "co2_in_kg": 0.0,
            "subsidy": None,
            "rest_investment_in_euro": 0.0,
            "lifetime_in_years": None,
            "investment_for_simulated_period_in_euro": 0.0,
            "rest_investment_for_simulated_period_in_euro": 0.0,
            "co2_for_simulated_period_in_kg": 0.0,
        },
        "without_hp": {
            "investment_in_euro": 0.0,
            "co2_in_kg": 0.0,
            "subsidy": None,
            "rest_investment_in_euro": 0.0,
            "lifetime_in_years": None,
            "investment_for_simulated_period_in_euro": 0.0,
            "rest_investment_for_simulated_period_in_euro": 0.0,
            "co2_for_simulated_period_in_kg": 0.0,
        },
    }

    for building_object in building_objects_in_district_list:
        totals_per_building: Dict[str, Dict[str, Optional[float]]] = {
            "all_components": {
                "investment_in_euro": 0.0,
                "co2_in_kg": 0.0,
                "subsidy": None,
                "rest_investment_in_euro": 0.0,
                "lifetime_in_years": None,
                "investment_for_simulated_period_in_euro": 0.0,
                "rest_investment_for_simulated_period_in_euro": 0.0,
                "co2_for_simulated_period_in_kg": 0.0,
            },
            "without_hp": {
                "investment_in_euro": 0.0,
                "co2_in_kg": 0.0,
                "subsidy": None,
                "rest_investment_in_euro": 0.0,
                "lifetime_in_years": None,
                "investment_for_simulated_period_in_euro": 0.0,
                "rest_investment_for_simulated_period_in_euro": 0.0,
                "co2_for_simulated_period_in_kg": 0.0,
            },
        }

        for component in components:
            component_unwrapped = component.my_component

            # The building a component belongs to is read from its structured identity instead of
            # being guessed from a substring of its runtime name.
            if building_object == component_unwrapped.component_id.building_label:
                capex: CapexCostDataClass = component_unwrapped.capital_cost_data(
                    simulation_parameters=simulation_parameters
                )
                # filter out none type values
                if any(v is None for v in asdict(capex).values()):
                    log.debug(
                        f"Component {component_unwrapped.component_name} has None capex value and will therefore be skipped."
                    )
                    log.debug(str(capex))
                    continue

                if capex.lifetime_in_years <= 0:
                    log.warning(f"Invalid lifetime in {component_unwrapped.component_name}, skipping entry.")
                    continue

                investment_in_euro = round(capex.capex_investment_cost_in_euro, 2)
                co2_in_kg = round(capex.device_co2_footprint_in_kg, 2)
                subsidy_pct = round(capex.subsidy_as_percentage_of_investment_costs, 2)
                rest_investment_in_euro = round(investment_in_euro * (1 - subsidy_pct), 2)
                lifetime_in_years = round(capex.lifetime_in_years, 2)
                investment_for_simulated_period_in_euro = round(capex.capex_investment_cost_for_simulated_period_in_euro, 2)
                rest_investment_for_simulated_period_in_euro = round(investment_for_simulated_period_in_euro * (1 - subsidy_pct), 2)
                co2_for_simulated_period_in_kg = round(capex.device_co2_footprint_for_simulated_period_in_kg, 2)

                # Add to total and subtotal
                for group in ["all_components", "without_hp"]:
                    if group == "without_hp" and isinstance(
                        component_unwrapped,
                        (MoreAdvancedHeatPumpHPLib, SimpleHeatSource),
                    ):
                        continue
                    group_totals = totals_per_building[group]
                    _accumulate_capex(group_totals, "investment_in_euro", investment_in_euro)
                    _accumulate_capex(group_totals, "co2_in_kg", co2_in_kg)
                    _accumulate_capex(group_totals, "rest_investment_in_euro", rest_investment_in_euro)
                    _accumulate_capex(group_totals, "investment_for_simulated_period_in_euro", investment_for_simulated_period_in_euro)
                    _accumulate_capex(group_totals, "rest_investment_for_simulated_period_in_euro", rest_investment_for_simulated_period_in_euro)
                    _accumulate_capex(group_totals, "co2_for_simulated_period_in_kg", co2_for_simulated_period_in_kg)

                capex_rows.append(
                    [
                        component_unwrapped.component_name,
                        investment_in_euro,
                        co2_in_kg,
                        subsidy_pct,
                        rest_investment_in_euro,
                        lifetime_in_years,
                        investment_for_simulated_period_in_euro,
                        rest_investment_for_simulated_period_in_euro,
                        co2_for_simulated_period_in_kg,
                    ]
                )

        if simulation_parameters.multiple_buildings:
            # Insert subtotal rows per building

            only_heatpump_dict: Dict[str, Optional[float]] = _capex_only_heatpump(
                totals_per_building["all_components"], totals_per_building["without_hp"]
            )
            capex_rows.extend(
                [
                    [None] * len(headline),
                    prepare_row_for_writing_to_table(
                        row_name=f"{building_object}_Total_without_heatpump",
                        dict_with_values=totals_per_building["without_hp"],
                    ),
                    prepare_row_for_writing_to_table(
                        row_name=f"{building_object}_Total_only_heatpump", dict_with_values=only_heatpump_dict
                    ),
                ]
            )
            # Total values per building
            capex_rows.extend(
                [
                    [None] * len(headline),
                    prepare_row_for_writing_to_table(
                        row_name=f"{building_object}_Total", dict_with_values=totals_per_building["all_components"]
                    ),
                ]
            )

        # Summarize total values
        for group in total_summary:  # pylint: disable=consider-using-dict-items
            for key in total_summary[group]:
                value = totals_per_building[group][key]
                if isinstance(value, float):
                    value = round(value, 2)
                else:
                    continue
                _accumulate_capex(total_summary[group], key, value)

    # Final total rows
    only_heatpump_dict = _capex_only_heatpump(
        total_summary["all_components"], total_summary["without_hp"]
    )

    capex_rows.extend(
        [
            [None] * len(headline),
            prepare_row_for_writing_to_table(
                row_name="Total_without_heatpump", dict_with_values=total_summary["without_hp"]
            ),
            prepare_row_for_writing_to_table(row_name="Total_only_heatpump", dict_with_values=only_heatpump_dict),
        ]
    )
    # Total values
    capex_rows.extend(
        [
            [None] * len(headline),
            prepare_row_for_writing_to_table(row_name="Total", dict_with_values=total_summary["all_components"]),
        ]
    )

    # Export to CSV
    pathname = os.path.join(simulation_parameters.result_directory, "investment_cost_co2_footprint.csv")
    capex_df = pd.DataFrame(capex_rows, columns=headline)
    capex_df.to_csv(pathname, index=False, header=True, encoding="utf8", sep=";")

    return [headline] + capex_rows

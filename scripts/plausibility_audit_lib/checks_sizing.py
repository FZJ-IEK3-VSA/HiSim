"""P1 checks of the sizes and yearly figures: HiSim's own plausibility ranges, PV, battery, buffer, heat pump and boiler."""

from __future__ import annotations

from dataclasses import replace
from typing import ClassVar, Dict, List, Mapping, Optional, Tuple

from hisim.components.advanced_battery_bslib import BatteryConfig
from hisim.components.generic_boiler import GenericBoiler
from hisim.components.generic_pv_system import PVSystemConfig
from hisim.components.more_advanced_heat_pump import MoreAdvancedHeatPumpHPLibConfig
from hisim.components.shared.water_vessel import BufferHeatLoss
from hisim.components.simple_water_storage import SimpleHotWaterStorage, SimpleHotWaterStorageConfig
from hisim.config.context import SizingContext
from hisim.loadtypes import EnergyBalanceCarrier, StatisticRole
from hisim.postprocessing.energy_balance.figure.graph import GraphBuilder
from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputs
from hisim.postprocessing.energy_balance.figure.metrics import Metrics, PlausibilityTable
from scripts.plausibility_audit_lib.catalogue import AuditLog, Check, Checks, Evidence
from scripts.plausibility_audit_lib.run_data import RunData


class RangeChecks:
    """Family 3: every metric of ``plausibility_ranges.yaml`` lies in the range that file gives.

    HiSim computes the metrics for the figures of the Sankey and judges them there too; the audit asks the same code.
    """

    #: The range of the hours below the heating set point, which says nothing about a house without heating.
    UNDERHEATING: ClassVar[str] = "building_underheating_degree_hours"
    #: The open task about each range that a shipped house misses for a known reason, by the range's id.
    KNOWN_FAULTS: ClassVar[Mapping[str, str]] = {
        UNDERHEATING: "hisim-audit-heating-season-override-w3x4",
        "battery_equivalent_full_cycles_annual": "hisim-audit-battery-sizing-law-c4d5",
        "battery_round_trip_efficiency_ac_to_ac": "hisim-battery-round-trip-room-heat-h4t9",
    }

    @classmethod
    def run(cls, run: RunData, log: AuditLog) -> None:
        """Judge each range of the file for every component it applies to, and skip the ranges without one."""
        if run.balance is None or not any((run.results_dir / path).is_file() for path in SankeyInputs.VIEW_PATHS):
            log.skip(Checks.PLAUSIBILITY_RANGE, f"the run has no {RunData.BALANCE_FILE} or no energy_sankey.json")
            return
        inputs = SankeyInputs.from_result_directory(run.results_dir)
        table = PlausibilityTable.load()
        space_heat = run.space_heat_of_buildings_in_kilowatt_hour()
        judged = set()
        for finding in Metrics.evaluate_graph(GraphBuilder.build(inputs), inputs, table):
            entry = finding.range_entry
            judged.add(entry.range_id)
            if entry.range_id == cls.UNDERHEATING and space_heat.get(finding.node_name) == 0.0:
                log.skip(Checks.PLAUSIBILITY_RANGE, "nothing heats the building", entry.range_id)
                continue
            log.measure(f"{finding.metric}:{finding.node_name}", finding.value, finding.unit)
            log.judge(
                replace(Checks.PLAUSIBILITY_RANGE, bead=cls.KNOWN_FAULTS.get(entry.range_id, "")), finding.status == "ok",
                Evidence(
                    f"'{finding.node_name}': {finding.metric.replace('_', ' ')} is {finding.value:.4g}, {finding.status} the range {entry.formatted_range()}",
                    f"{entry.range_id} of {PlausibilityTable.PATH.name}: {entry.basis}", run.path(RunData.BALANCE_FILE),
                ),
                f"{finding.node_name}: {finding.metric}",
            )
        for entry in table.ranges:
            if entry.range_id not in judged:
                is_too_short = entry.metric in Metrics.ANNUAL_METRICS and not run.is_full_year
                reason = "the run is shorter than a year" if is_too_short else f"no {entry.role.value} with this metric"
                log.skip(Checks.PLAUSIBILITY_RANGE, reason, entry.range_id)


class DeviceSizeChecks:
    """Family 3: PV area against the roof, battery against its sizing law, buffer against its loss."""

    #: Half of a roof is one side of a gable; a tenth of margin on top (estimate of the specification).
    LARGEST_ROOF_SHARE_OF_ONE_ORIENTATION: ClassVar[float] = 0.55
    #: In W/(m²·K) (estimate of the specification).
    LARGEST_BUFFER_U_VALUE: ClassVar[float] = 1.2
    #: Of the space heat the building gets (estimate of the specification).
    LARGEST_BUFFER_LOSS_SHARE: ClassVar[float] = 0.05

    @classmethod
    def run(cls, run: RunData, log: AuditLog) -> None:
        """Judge the PV modules, the batteries and the space-heating buffers of the run."""
        cls._judge_pv_area(run, log)
        cls._judge_battery(run, log)
        cls._judge_buffer(run, log)

    @staticmethod
    def module_areas_in_m2(run: RunData) -> Dict[Tuple[float, float], float]:
        """Return the module area of all PV arrays by their orientation, azimuth and tilt in degrees, in m²."""
        areas: Dict[Tuple[float, float], float] = {}
        states = ((run.balance or {}).get("statistics") or {}).get("states") or {}
        for name in run.components_of(PVSystemConfig.MAIN_CLASS):
            for state in states.get(name, {}).values():
                if state.get("role") == StatisticRole.ELECTRIC_OUTPUT_POWER.value and state.get("module_area_in_square_metre") is not None:
                    orientation = (float(run.config(name)["azimuth"]), float(run.config(name)["tilt"]))
                    areas[orientation] = areas.get(orientation, 0.0) + float(state["module_area_in_square_metre"])
        return areas

    @classmethod
    def _judge_pv_area(cls, run: RunData, log: AuditLog) -> None:
        """Judge that the modules of one orientation fit on one side of the roof."""
        areas, roofs = cls.module_areas_in_m2(run), run.kpi("Rooftop area")
        if not areas or len(roofs) != 1:
            log.skip(Checks.PV_ROOF_SHARE, f"needs PV with a module area and one building with a roof area, found {len(areas)} orientations and {len(roofs)} roofs")
            return
        roof_area = next(iter(roofs.values()))
        for (azimuth, tilt), area in areas.items():
            subject = f"azimuth {azimuth:g}°, tilt {tilt:g}°"
            log.measure(f"pv_roof_share:{subject}", area / roof_area, "-")
            log.judge(
                Checks.PV_ROOF_SHARE, area <= cls.LARGEST_ROOF_SHARE_OF_ONE_ORIENTATION * roof_area,
                Evidence(
                    f"PV modules of {area:.1f} m² in one orientation cover {100 * area / roof_area:.0f} % of the roof ({roof_area:.1f} m², all slopes)",
                    f"One side of a gable roof is half of it; the limit is {100 * cls.LARGEST_ROOF_SHARE_OF_ONE_ORIENTATION:g} % ({subject}).",
                    run.path(RunData.BALANCE_FILE),
                ),
                subject,
            )

    @staticmethod
    def household_electricity_in_kilowatt_hour_per_year(run: RunData) -> Optional[float]:
        """Return the yearly household electricity the battery's law reads, in kWh, or None when the run does not state it.

        The sizing record holds it when the law sized the battery; otherwise it is the residents' KPI of a full year.
        """
        fact = "household_electricity_consumption_in_kwh_per_year"
        for entry in ((run.realized_audit or {}).get("components") or {}).values():
            for sized in entry.get("sized_fields") or []:
                values = [value for source, value in sized["inputs"] if str(source).endswith(f".{fact}")]
                if values:
                    return float(sum(values))
        households = run.kpi("Residents' total electricity consumption")
        return sum(households.values()) if households and run.is_full_year else None

    @classmethod
    def _judge_battery(cls, run: RunData, log: AuditLog) -> None:
        """Judge that no home battery is larger than ``BatteryConfig.CAPACITY_LAW`` makes it for the household and the PV."""
        batteries = run.components_of(BatteryConfig.MAIN_CLASS)
        household = cls.household_electricity_in_kilowatt_hour_per_year(run)
        if not batteries or household is None:
            log.skip(Checks.BATTERY_CAPACITY, "the run has no home battery" if not batteries else "the run does not state the household's yearly electricity")
            return
        peak_powers = tuple(float(run.config(name)["power_in_watt"]) for name in run.components_of(PVSystemConfig.MAIN_CLASS))
        largest = BatteryConfig.CAPACITY_LAW.evaluate(
            SizingContext(household_electricity_consumption_in_kwh_per_year=household, pv_peak_power_in_watt=peak_powers)
        )
        for name in batteries:
            capacity = float(run.config(name)["custom_battery_capacity_generic_in_kilowatt_hour"])
            log.judge(
                Checks.BATTERY_CAPACITY, capacity <= largest,
                Evidence(
                    f"'{name}' holds {capacity:g} kWh, its sizing law gives {largest:g} kWh",
                    f"Household {household:.0f} kWh a year, PV {sum(peak_powers) / 1000.0:.1f} kWp; {BatteryConfig.CAPACITY_LAW.describe()}",
                    run.path(RunData.REALIZED_FILE),
                ),
                name,
            )

    @classmethod
    def _judge_buffer(cls, run: RunData, log: AuditLog) -> None:
        """Judge the insulation of every space-heating buffer and the share of the space heat it loses."""
        buffers = run.components_of(SimpleHotWaterStorageConfig.MAIN_CLASS)
        if not buffers:
            log.skip(Checks.BUFFER_U_VALUE, "the run has no space-heating buffer")
        for name in buffers:
            u_value = float(run.config(name)["heat_transfer_coefficient_in_watt_per_m2_per_kelvin"])
            volume_in_liter = float(run.config(name)["volume_heating_water_storage_in_liter"])
            # A tank below about 107 l has more surface per litre, so a new one may have a larger U-value.
            largest = max(cls.LARGEST_BUFFER_U_VALUE, BufferHeatLoss.heat_transfer_coefficient_in_watt_per_m2_per_kelvin(volume_in_liter))
            log.judge(
                Checks.BUFFER_U_VALUE, u_value <= largest,
                Evidence(
                    f"The U-value of '{name}' is {u_value:g} W/(m²·K), more than {largest:g}",
                    "An insulated buffer loses less.",
                    run.path(RunData.REALIZED_FILE),
                ),
                name,
            )
        space_heat = sum(run.space_heat_of_buildings_in_kilowatt_hour().values())
        balanced = run.balance_components(SimpleHotWaterStorage.__name__)
        if not balanced or space_heat <= 0.0:
            log.skip(Checks.BUFFER_LOSS_SHARE, "the energy balance has no buffer, or no space heat for a building")
            return
        for entry in balanced:
            loss = run.released_loss_in_kilowatt_hour(entry)
            log.measure(f"buffer_loss_share:{entry['component']}", 100.0 * loss / space_heat, "%")
            log.judge(
                Checks.BUFFER_LOSS_SHARE, loss <= cls.LARGEST_BUFFER_LOSS_SHARE * space_heat,
                Evidence(
                    f"'{entry['component']}' loses {loss:.0f} kWh, {100 * loss / space_heat:.1f} % of the space heat (limit {100 * cls.LARGEST_BUFFER_LOSS_SHARE:g} %)",
                    f"The building gets {space_heat:.0f} kWh of space heat.", run.path(RunData.BALANCE_FILE),
                ),
                entry["component"],
            )


class GeneratorChecks:
    """Family 3: seasonal performance of an air-source heat pump by use, and the efficiency of a gas boiler."""

    #: Estimates of the specification, dimensionless.
    SPF_SPACE_HEATING: ClassVar[Tuple[float, float]] = (2.0, 6.5)
    SPF_HOT_WATER: ClassVar[Tuple[float, float]] = (1.8, 4.5)
    GAS_BOILER_EFFICIENCY: ClassVar[Tuple[float, float]] = (0.70, 1.08)

    @classmethod
    def run(cls, run: RunData, log: AuditLog) -> None:
        """Judge both seasonal performance factors of every air-source heat pump and every gas boiler's efficiency."""
        air_source = [name for name in run.components_of(MoreAdvancedHeatPumpHPLibConfig.MAIN_CLASS) if run.config(name).get("fluid_primary_side") == "air"]
        space_heating = cls._ratios(run, "Heating output energy of SH heat pump", "Electrical input energy for heating of SH heat pump")
        hot_water = cls._ratios(run, "Heating output energy of DHW heat pump", "DHW heat pump total electricity consumption")
        for check, ratios, bounds, use in (
            (Checks.SPF_SPACE_HEATING, space_heating, cls.SPF_SPACE_HEATING, "space heating"),
            (Checks.SPF_HOT_WATER, hot_water, cls.SPF_HOT_WATER, "hot water"),
        ):
            names = [name for name in air_source if name in ratios]
            if not names:
                log.skip(check, f"no air-source heat pump with KPIs of its heat and electricity for {use}")
            for name in names:
                cls._judge_ratio(run, log, check, (name, f"performance factor for {use}", RunData.KPI_FILE), ratios[name], bounds)
        cls._judge_gas_boilers(run, log)

    @staticmethod
    def _ratios(run: RunData, heat_kpi: str, electricity_kpi: str) -> Dict[str, float]:
        """Return the heat per electricity of every component with both KPIs that drew electricity."""
        heat = {component: value for (_, component), value in run.kpi(heat_kpi).items()}
        electricity = {component: value for (_, component), value in run.kpi(electricity_kpi).items()}
        return {name: heat[name] / electricity[name] for name in heat if electricity.get(name, 0.0) > 0.0}

    @staticmethod
    def _judge_ratio(run: RunData, log: AuditLog, check: Check, what: Tuple[str, str, str], ratio: float, bounds: Tuple[float, float]) -> None:
        """Judge one ratio, described by component, name and file, against its inclusive bounds, and keep it as a metric."""
        name, quantity, filename = what
        log.measure(f"{quantity}:{name}", ratio, "-")
        log.judge(
            check, bounds[0] <= ratio <= bounds[1],
            Evidence(
                f"The {quantity} of '{name}' is {ratio:.2f}, outside {bounds[0]:g} to {bounds[1]:g}",
                "Energy out over energy in, over the run.",
                run.path(filename),
            ),
            name,
        )

    @classmethod
    def _judge_gas_boilers(cls, run: RunData, log: AuditLog) -> None:
        """Judge the heat a gas boiler gives per gas it burns, both from the energy balance."""
        gas = EnergyBalanceCarrier.NATURAL_GAS.value
        heat_carriers = (EnergyBalanceCarrier.SPACE_HEATING_HEAT.value, EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT.value)
        boilers: List[Tuple[str, float]] = []
        for entry in run.balance_components(GenericBoiler.__name__):
            burnt = float(entry["carriers"].get(gas, {}).get("consumption_kwh", 0.0))
            if burnt > 0.0:
                heat = sum(float(entry["carriers"].get(carrier, {}).get("production_kwh", 0.0)) for carrier in heat_carriers)
                boilers.append((entry["component"], heat / burnt))
        if not boilers:
            log.skip(Checks.GAS_BOILER_EFFICIENCY, "no gas boiler that burnt gas")
        for name, efficiency in boilers:
            cls._judge_ratio(run, log, Checks.GAS_BOILER_EFFICIENCY, (name, "efficiency", RunData.BALANCE_FILE), efficiency, cls.GAS_BOILER_EFFICIENCY)

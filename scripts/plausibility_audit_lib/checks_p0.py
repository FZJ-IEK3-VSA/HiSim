"""P0 checks: the energy balance, whole numbers in every file, and agreement between the files of one run."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple

import numpy as np
import pandas as pd

from hisim.components.advanced_battery_bslib import Battery
from hisim.components.more_advanced_heat_pump import MoreAdvancedHeatPumpHPLib as HeatPump
from hisim.components.simple_water_storage import SimpleHotWaterStorage
from hisim.contracts.energy_ratio import EnergyRatioName
from hisim.contracts.kpi_names import BatteryKpiNames
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.contracts.setup_kind import SetupKind
from hisim.simulationparameters import SimulationParameters
from scripts.plausibility_audit_lib.catalogue import AuditLog, Check, Checks, Evidence
from scripts.plausibility_audit_lib.models import flatten_kpis, parse_power_to_kw
from scripts.plausibility_audit_lib.run_data import RunData


def is_cooling_enabled(realized_yaml: Optional[Dict[str, Any]]) -> bool:
    """Return whether a realized energy system cools: it has an air conditioner, or a component with ``cooling_enabled: true``."""
    components = (realized_yaml or {}).get("components") or {}
    return any(
        str(entry.get("class", "")).endswith(".AirConditioner") or (entry.get("config") or {}).get("cooling_enabled") is True
        for entry in components.values()
    )


class BalanceChecks:
    """Family 1, first half: ``balance_report.json`` closes, by the tolerance the report itself states."""

    #: The lists of the report that must be empty, with their check. ``unmetered`` holds its list under ``ports``.
    LISTS: ClassVar[Tuple[Tuple[str, Check], ...]] = (
        ("loop_faults", Checks.LOOP_FAULTS),
        ("unlinked", Checks.UNLINKED),
        ("unmetered", Checks.UNMETERED),
        ("undeclared", Checks.UNDECLARED),
    )

    @classmethod
    def run(cls, run: RunData, log: AuditLog) -> None:
        """Judge the verdict, the four lists of faults, every component and every meter of the balance report."""
        if run.balance is None:
            for check in (Checks.BALANCE_VERDICT, *(check for _, check in cls.LISTS), Checks.COMPONENT_CLOSURE, Checks.METER_AGREEMENT):
                log.skip(check, f"the run has no {RunData.BALANCE_FILE}")
            return
        path = run.path(RunData.BALANCE_FILE)
        verdict, components = run.balance["verdict"], run.balance["components"]
        log.judge(
            Checks.BALANCE_VERDICT,
            verdict == "closes" or (verdict == "nothing_declared" and not components),
            Evidence(f"The energy balance says '{verdict}' instead of 'closes'", f"{len(components)} components declare energy ports.", path),
        )
        is_demo = (run.realized or {}).get("setup_kind") == SetupKind.DEMO.value
        for name, check in cls.LISTS:
            entries = run.balance[name]
            items = entries["ports"] if isinstance(entries, dict) else entries
            if items and is_demo and check in (Checks.UNLINKED, Checks.UNDECLARED):
                log.skip(check, f"a demo may leave parts out, HiSim's own rules allow it; it lists {len(items)}")
                continue
            log.judge(check, not items, Evidence(f"The energy balance lists {len(items)} {name.replace('_', ' ')}", f"The first of them: {items[:5]}", path))
        cls._judge_components(run.balance, path, log)
        meters = run.balance["meters"]
        if not meters:
            log.skip(Checks.METER_AGREEMENT, "the run has no meter")
        for meter in meters:
            log.judge(
                Checks.METER_AGREEMENT,
                meter["verdict"] == "agrees",
                Evidence(f"Meter '{meter['meter']}' says '{meter['verdict']}' instead of 'agrees'", str(meter)[:600], path),
                meter["meter"],
            )

    @staticmethod
    def _judge_components(balance: Mapping[str, Any], path: str, log: AuditLog) -> None:
        """Judge every component by its verdict and by the report's run tolerance (fixed floor or share of throughput)."""
        if not balance["components"]:
            log.skip(Checks.COMPONENT_CLOSURE, "no component declares an energy port")
            return
        tolerance = balance["tolerance"]
        tolerance_percent = 100.0 * float(tolerance["annual_relative"])
        absolute_kwh = float(tolerance.get("absolute_kwh", 0.0))
        residuals = {entry["component"]: abs(float(entry["residual_percent"])) for entry in balance["components"]}
        log.measure("balance_worst_residual_percent", max(residuals.values()), "%")
        for entry in balance["components"]:
            name = entry["component"]
            within_absolute = absolute_kwh > 0.0 and abs(float(entry["residual_kwh"])) <= absolute_kwh
            within_relative = residuals[name] <= tolerance_percent
            log.judge(
                Checks.COMPONENT_CLOSURE,
                entry["verdict"] == "closes" and (within_absolute or within_relative),
                Evidence(
                    f"The balance of '{name}' is off by {residuals[name]:.3g} % of its throughput (tolerance max({absolute_kwh:g} kWh, {tolerance_percent:g} %))",
                    f"verdict {entry['verdict']}, residual {entry['residual_kwh']:.3g} kWh, {entry['failing_steps']} failing steps",
                    path,
                ),
                name,
            )


class IntegrityChecks:
    """Family 1, second half: the result files hold whole numbers for every step, and no output is dead."""

    @classmethod
    def run(cls, run: RunData, log: AuditLog) -> None:
        """Judge the numbers and rows of the result files, the defrost outputs and the cooling Sankeys."""
        cls._judge_results_file(run, log)
        cls._judge_kpis_finite(run, log)
        cls._judge_defrost(run, log)
        cls._judge_cooling_sankeys(run, log)

    @staticmethod
    def _judge_results_file(run: RunData, log: AuditLog) -> None:
        """Judge that ``all_results.csv`` has one row per step and a finite number in every cell."""
        if run.results is None:
            for check in (Checks.RESULTS_FINITE, Checks.ROW_COUNT):
                log.skip(check, f"the run has no {RunData.RESULTS_FILE}")
            return
        path = run.path(RunData.RESULTS_FILE)
        numbers = run.results.apply(pd.to_numeric, errors="coerce")
        bad = [str(column) for column, is_finite in zip(numbers.columns, np.isfinite(numbers.to_numpy(dtype=float)).all(axis=0), strict=True) if not is_finite]
        log.judge(
            Checks.RESULTS_FINITE, not bad,
            Evidence(f"{len(bad)} columns of {RunData.RESULTS_FILE} hold NaN, infinity or text", f"The first of them: {bad[:10]}", path),
        )
        log.judge(
            Checks.ROW_COUNT, len(run.results) == run.expected_steps,
            Evidence(
                f"{RunData.RESULTS_FILE} has {len(run.results)} rows for {run.expected_steps} steps",
                f"The simulation parameters ask for {run.run_hours:g} h in steps of {run.seconds_per_timestep} s.", path,
            ),
        )

    @staticmethod
    def _judge_kpis_finite(run: RunData, log: AuditLog) -> None:
        """Judge that no KPI is NaN or infinite, which every comparison with a bound would let through."""
        if run.raw_kpis is None:
            log.skip(Checks.KPIS_FINITE, f"the run has no {RunData.KPI_FILE}")
            return
        bad = [key for key, (value, *_) in flatten_kpis(run.raw_kpis).items() if value is not None and not np.isfinite(value)]
        log.judge(
            Checks.KPIS_FINITE, not bad,
            Evidence(f"{len(bad)} KPIs are NaN or infinite", f"The first of them: {bad[:10]}", run.path(RunData.KPI_FILE)),
        )

    @staticmethod
    def _judge_defrost(run: RunData, log: AuditLog) -> None:
        """Judge that a heat pump that spent time defrosting also reports the heat and, at short steps, the events.

        Defrost time and events are running counts, so their last value is that of the run. Steps longer than the
        part-load threshold average the defrosts into a time fraction and count none.
        """
        heat_pumps = run.publishers(HeatPump.DefrostTimeInSeconds)
        defrosting = [name for name in heat_pumps if run.series(name, HeatPump.DefrostTimeInSeconds).iloc[-1] > 0.0]
        if not defrosting:
            reason = "no heat pump defrosted" if heat_pumps else f"no result column {HeatPump.DefrostTimeInSeconds}"
            log.skip(Checks.DEFROST_HEAT, reason)
            log.skip(Checks.DEFROST_EVENTS, reason)
            return
        threshold = (run.simulation or {}).get("part_load_above_seconds", SimulationParameters.PART_LOAD_ABOVE_SECONDS_DEFAULT)
        path = run.path(RunData.RESULTS_FILE)
        for name in defrosting:
            spent = f"{run.series(name, HeatPump.DefrostTimeInSeconds).iloc[-1] / 3600.0:.1f} h of defrosting"
            log.judge(
                Checks.DEFROST_HEAT, run.series(name, HeatPump.DefrostHeatFromCircuitInWatt).sum() > 0.0,
                Evidence(f"'{name}' defrosts but draws no heat for it", f"{HeatPump.DefrostHeatFromCircuitInWatt} is 0 over {spent}.", path), name,
            )
            if run.seconds_per_timestep > threshold:
                log.skip(Checks.DEFROST_EVENTS, f"steps of {run.seconds_per_timestep} s (above {threshold:g} s) count no defrosts", name)
                continue
            log.judge(
                Checks.DEFROST_EVENTS, run.series(name, HeatPump.DefrostEvents).iloc[-1] > 0.0,
                Evidence(f"'{name}' defrosts but counts no defrost", f"{HeatPump.DefrostEvents} ends at 0 after {spent}.", path), name,
            )

    @staticmethod
    def _judge_cooling_sankeys(run: RunData, log: AuditLog) -> None:
        """Judge that a house without cooling gets no cooling Sankey."""
        directory = run.results_dir / "energy_sankeys"
        if not directory.is_dir() or run.realized is None:
            log.skip(Checks.COOLING_SANKEY, f"the run has no energy_sankeys/ or no {RunData.REALIZED_FILE}")
            return
        if is_cooling_enabled(run.realized):
            log.skip(Checks.COOLING_SANKEY, "the house is cooled")
            return
        drawn = [name for name in ("cooling.html", "cooling_subsystem.html") if (directory / name).is_file()]
        log.judge(
            Checks.COOLING_SANKEY, not drawn,
            Evidence(f"The run draws {' and '.join(drawn)} for a house that is not cooled", "No air conditioner and no cooling_enabled: true.", str(directory)),
        )


class ConsistencyChecks:
    """Family 2: KPIs, energy balance, Sankey and result columns state the same numbers."""

    EMS_TOLERANCE: ClassVar[float] = 0.02
    BUFFER_TOLERANCE: ClassVar[float] = 0.01
    BATTERY_TOLERANCE: ClassVar[float] = 0.02
    #: What the rounding of the loss KPIs to 0.1 kWh can add up to, in kWh; it matters in a run of a few days.
    LOSS_ROUNDING_IN_KILOWATT_HOUR: ClassVar[float] = 0.1
    PEAK_TOLERANCE: ClassVar[float] = 0.02
    #: Half of the last digit the Sankey's data panel prints, in kW.
    PANEL_ROUNDING_IN_KILOWATT: ClassVar[float] = 0.005
    #: The panel's rows of the Sankey with the KPI each one states and the meter's column behind it.
    PEAKS: ClassVar[Tuple[Tuple[str, str, str], ...]] = (
        ("Peak grid import", "Max power from grid", "ElectricityFromGridInWatt"),
        ("Peak grid export", "Max power to grid", "ElectricityToGridInWatt"),
    )
    NUMBER_WITH_UNIT: ClassVar["re.Pattern[str]"] = re.compile(r"^(-?[\d.]+(?:e[-+]?\d+)?) (\S+)$")

    @classmethod
    def run(cls, run: RunData, log: AuditLog) -> None:
        """Judge the grid import, the losses of buffer and battery, the peaks and the heat pump's heat over electricity by month."""
        cls._judge_ems_grid_import(run, log)
        cls._judge_buffer_loss(run, log)
        cls._judge_battery_loss(run, log)
        cls._judge_sankey_peaks(run, log)
        cls._judge_kpi_peaks(run, log)
        MonthlyCopChecks.run(run, log)

    @staticmethod
    def _deviation(stated: float, reference: float) -> float:
        """Return how far two energies are apart, as a share of the reference or of 1 kWh, whichever is larger."""
        return abs(stated - reference) / max(1.0, abs(reference))

    @classmethod
    def _losses_agree(cls, stated: float, reference: float, tolerance: float) -> bool:
        """Return whether two losses in kWh are the same within a relative tolerance or the rounding of the KPIs."""
        return abs(stated - reference) <= max(tolerance * abs(reference), cls.LOSS_ROUNDING_IN_KILOWATT_HOUR)

    @classmethod
    def _judge_ems_grid_import(cls, run: RunData, log: AuditLog) -> None:
        """Judge per building that the energy manager's grid imports by load add up to the import of the meters."""
        shares: Dict[str, List[Tuple[str, float]]] = {}
        for address, entry in run.kpis.entries(tag=KpiTagEnumClass.ENERGY_MANAGEMENT_SYSTEM) if run.kpis is not None else []:
            if entry["unit"] == "kWh" and address.name.endswith("from grid"):
                shares.setdefault(address.building, []).append((address.name, float(entry["value"])))
        imports: Dict[str, float] = {}
        for (building, _), value in run.kpi("Total energy from grid").items():
            imports[building] = imports.get(building, 0.0) + value
        if not set(shares) & set(imports):
            log.skip(Checks.EMS_GRID_IMPORT, "no building has both an energy manager's grid imports and an electricity meter among its KPIs")
            return
        for building in sorted(set(shares) & set(imports)):
            total = sum(value for _, value in shares[building])
            log.measure(f"ems_grid_import_sum:{building}", total, "kWh")
            log.judge(
                Checks.EMS_GRID_IMPORT, cls._deviation(total, imports[building]) <= cls.EMS_TOLERANCE,
                Evidence(
                    f"The energy manager's grid imports by load add up to {total:.0f} kWh, the meter imports {imports[building]:.0f} kWh",
                    "; ".join(f"{name} {value:.1f} kWh" for name, value in shares[building]), run.path(RunData.KPI_FILE),
                ),
                building,
            )

    @classmethod
    def _judge_buffer_loss(cls, run: RunData, log: AuditLog) -> None:
        """Judge that each buffer's standby-loss KPI is the loss the energy balance books for it."""
        kpis = {component: value for (_, component), value in run.kpi("Standby heat loss of Hot water storage").items()}
        buffers = {entry["component"]: entry for entry in run.balance_components(SimpleHotWaterStorage.__name__)}
        if not set(kpis) & set(buffers):
            log.skip(Checks.BUFFER_LOSS, "no space-heating buffer with both a standby-loss KPI and an energy balance")
            return
        for name in sorted(set(kpis) & set(buffers)):
            balance_loss = run.released_loss_in_kilowatt_hour(buffers[name])
            deviation = cls._deviation(kpis[name], balance_loss)
            log.judge(
                Checks.BUFFER_LOSS, cls._losses_agree(kpis[name], balance_loss, cls.BUFFER_TOLERANCE),
                Evidence(
                    f"The standby loss of '{name}' is {kpis[name]:.1f} kWh in the KPIs and {balance_loss:.1f} kWh in the energy balance ({100 * deviation:.1f} %)",
                    f"The tolerance is {100 * cls.BUFFER_TOLERANCE:g} %.", run.path(RunData.KPI_FILE),
                ),
                name,
            )

    @classmethod
    def _judge_battery_loss(cls, run: RunData, log: AuditLog) -> None:
        """Judge that the loss and standby KPIs of each battery, and of each building, are the loss the energy balance books.

        The battery's own KPIs say in which building it stands. A battery that only the KPIs or only the balance know is a
        finding, and so is a building with batteries but without a total.
        """
        booked = {entry["component"]: run.released_loss_in_kilowatt_hour(entry) for entry in run.balance_components(Battery.__name__)}
        losses = run.kpi(BatteryKpiNames.LOSSES, KpiTagEnumClass.BATTERY.value)
        standbys = run.kpi(BatteryKpiNames.STANDBY_ENERGY, KpiTagEnumClass.BATTERY.value)
        reported = {component for _, component in losses if component}
        if run.balance is None or run.kpis is None or (not booked and not reported):
            log.skip(Checks.BATTERY_LOSS, "no home battery with both a loss KPI and an energy balance")
            return
        for name in sorted(set(booked) | reported):
            sides = {
                "loss KPI": name in reported, "standby KPI": any(component == name for _, component in standbys), "energy balance": name in booked,
            }
            log.judge(
                Checks.BATTERY_LOSS, all(sides.values()),
                Evidence(
                    f"The battery '{name}' has no {' and no '.join(side for side, is_there in sides.items() if not is_there)}",
                    "Its loss cannot be compared.", run.path(RunData.KPI_FILE),
                ),
                name,
            )
        batteries_of: Dict[str, List[str]] = {}
        for building, name in sorted(losses):
            if name in booked and (building, name) in standbys:
                batteries_of.setdefault(building, []).append(name)
        for building, batteries in batteries_of.items():
            for name, members in [(name, [name]) for name in batteries] + [("", batteries)]:
                subject = name or f"all batteries of {building}"
                loss = losses.get((building, name))
                if loss is None:
                    log.judge(
                        Checks.BATTERY_LOSS, False,
                        Evidence(f"The building {building} has batteries but no total of their losses", "", run.path(RunData.KPI_FILE)), subject,
                    )
                    continue
                standby = sum(standbys[(building, member)] for member in members)
                balance_loss = sum(booked[member] for member in members)
                log.judge(
                    Checks.BATTERY_LOSS, cls._losses_agree(loss + standby, balance_loss, cls.BATTERY_TOLERANCE),
                    Evidence(
                        f"The loss of {', '.join(members)} is {loss + standby:.1f} kWh in the KPIs and {balance_loss:.1f} kWh in the energy balance",
                        f"Losses {loss:.1f} kWh and standby {standby:.1f} kWh; the tolerance is {100 * cls.BATTERY_TOLERANCE:g} %.",
                        run.path(RunData.KPI_FILE),
                    ),
                    subject,
                )

    @classmethod
    def panel_peaks_in_kilowatt(cls, run: RunData) -> Dict[str, float]:
        """Return the peak rows of the Sankey's data panel by label, in kW, read from the text of ``overall.svg``.

        A row is two neighbouring texts, ``Peak grid import`` and ``6.60 kW``.

        Raises:
            ValueError: If the text after a label is no power: the panel's layout changed and the check would go blind.
        """
        path = run.results_dir / "energy_sankeys" / "overall.svg"
        if not path.is_file():
            return {}
        texts = ["".join(element.itertext()).strip() for element in ET.parse(path).iter() if element.tag.endswith("}text")]
        peaks: Dict[str, float] = {}
        for label, value in zip(texts, texts[1:], strict=False):
            if label in {row for row, _, _ in cls.PEAKS}:
                match = cls.NUMBER_WITH_UNIT.match(value)
                power = None if match is None else parse_power_to_kw(float(match[1]), match[2])
                if power is None:
                    raise ValueError(f"{path}: the text after '{label}' is {value!r}, not a power in W, kW or MW.")
                peaks[label] = power
        return peaks

    @classmethod
    def _judge_sankey_peaks(cls, run: RunData, log: AuditLog) -> None:
        """Judge that the Sankey prints the grid peaks of the KPIs; of several buildings it prints the highest."""
        panel = cls.panel_peaks_in_kilowatt(run)
        for label, kpi_name, _ in cls.PEAKS:
            kpis = run.kpi(kpi_name)
            if label not in panel or not kpis:
                log.skip(Checks.SANKEY_PEAKS, f"the run has no KPI '{kpi_name}' or no row '{label}' in energy_sankeys/overall.svg", label)
                continue
            peak = max(kpis.values())
            log.judge(
                Checks.SANKEY_PEAKS, abs(panel[label] - peak) <= max(cls.PEAK_TOLERANCE * peak, cls.PANEL_ROUNDING_IN_KILOWATT),
                Evidence(
                    f"The Sankey prints '{label}' as {panel[label]:g} kW, the KPI is {peak:.2f} kW",
                    "A factor of 1,000 is a mistake between W and kW.", str(run.results_dir / "energy_sankeys" / "overall.svg"),
                ),
                label,
            )

    @classmethod
    def _judge_kpi_peaks(cls, run: RunData, log: AuditLog) -> None:
        """Judge that each meter's peak KPIs are the largest values of its result columns."""
        for _, kpi_name, column in cls.PEAKS:
            meters = {component: value for (_, component), value in run.kpi(kpi_name).items() if component in run.publishers(column)}
            if not meters:
                log.skip(Checks.KPI_PEAKS, f"no meter has both the KPI '{kpi_name}' and the result column {column}", kpi_name)
            for name, stated in meters.items():
                peak = float(run.series(name, column).max()) / 1000.0
                log.judge(
                    Checks.KPI_PEAKS, abs(stated - peak) <= cls.PEAK_TOLERANCE * peak,
                    Evidence(f"'{kpi_name}' of '{name}' is {stated:.2f} kW, its largest step {peak:.2f} kW", f"Column {column}.", run.path(RunData.KPI_FILE)),
                    f"{name}: {kpi_name}",
                )


class MonthlyCopChecks:
    """Family 2: a heat pump gives at least as much heat as it draws electricity, in every month and in both files."""

    #: The outputs whose sum is the heat of a purpose; the heat for the rooms is net of defrosts, with the cooling added back.
    HEAT_OF_PURPOSE: ClassVar[Mapping[EnergyRatioName, Tuple[str, ...]]] = {
        EnergyRatioName.SPACE_HEATING: (HeatPump.ThermalOutputPowerSH, HeatPump.ThermalPowerDrawnForCooling),
        EnergyRatioName.HOT_WATER: (HeatPump.ThermalOutputPowerDHW,),
    }

    @classmethod
    def run(cls, run: RunData, log: AuditLog) -> None:
        """Judge every heat pump month by month: heat over electricity from the steps, and as the monthly file states it."""
        heat_pumps = run.publishers(HeatPump.ElectricalInputPowerTotal)
        if not heat_pumps:
            for check in (Checks.COP_FROM_RESULTS, Checks.COP_OF_MONTHLY_FILE):
                log.skip(check, f"no result column {HeatPump.ElectricalInputPowerTotal}")
        for name in heat_pumps:
            heat, electricity = cls.monthly_heat_and_electricity_in_kilowatt_hour(run, name)
            is_drawing = electricity > 0.0
            if not is_drawing.any():
                for check in (Checks.COP_FROM_RESULTS, Checks.COP_OF_MONTHLY_FILE):
                    log.skip(check, "the heat pump draws no electricity for heating", name)
                continue
            cls._judge_ratio(run, log, name, (heat / electricity)[is_drawing])
            cls._judge_monthly_file(run, log, name)

    @staticmethod
    def monthly_heat_and_electricity_in_kilowatt_hour(run: RunData, name: str) -> Tuple[pd.Series, pd.Series]:
        """Return a heat pump's heat for rooms and hot water and the electricity it draws for them, by month, in kWh.

        The electricity is the total less what the compressor and the brine pump take for cooling.
        """
        heat = run.series(name, HeatPump.ThermalPowerDeliveredForSpaceHeating)
        if (name, HeatPump.ThermalOutputPowerDHW) in run.columns:
            heat = heat + run.series(name, HeatPump.ThermalOutputPowerDHW)
        electricity = (
            run.series(name, HeatPump.ElectricalInputPowerTotal)
            - run.series(name, HeatPump.ElectricalInputPowerForCooling)
            - run.series(name, HeatPump.ElectricalPowerBrinePumpForCoolingInWatt)
        )
        to_kilowatt_hours = run.hours_per_step / 1000.0
        months = pd.DatetimeIndex(heat.index).strftime("%Y-%m")
        return heat.groupby(months).sum() * to_kilowatt_hours, electricity.groupby(months).sum() * to_kilowatt_hours

    @staticmethod
    def _judge_ratio(run: RunData, log: AuditLog, name: str, ratio: pd.Series) -> None:
        """Judge the heat per electricity of the months in which the heat pump draws some."""
        low = {str(month): round(float(value), 2) for month, value in ratio.items() if not value >= 1.0}
        log.judge(
            Checks.COP_FROM_RESULTS, not low,
            Evidence(f"'{name}' gives less heat than it draws electricity in {len(low)} months", f"Heat over electricity: {low}", run.path(RunData.RESULTS_FILE)), name,
        )

    @classmethod
    def _judge_monthly_file(cls, run: RunData, log: AuditLog, name: str) -> None:
        """Judge what ``all_results_monthly.csv`` states as heat over electricity for the rooms and for the hot water.

        Each of the two must be there and at least 1 in every month in which the heat pump gives heat for it. A month in
        which it heats only the hot water has no value for the rooms.
        """
        outputs_by_purpose = {purpose: outputs for purpose, outputs in cls.HEAT_OF_PURPOSE.items() if (name, outputs[0]) in run.columns}
        missing = [purpose.value for purpose in outputs_by_purpose if (name, purpose.value) not in run.monthly_columns]
        if run.monthly is None or missing:
            log.skip(Checks.COP_OF_MONTHLY_FILE, f"the run has no {RunData.MONTHLY_FILE} with a column {' or '.join(missing)}", name)
            return
        low: Dict[str, float] = {}
        without_value: List[str] = []
        for purpose, outputs in outputs_by_purpose.items():
            heat_in_watt = sum((run.series(name, output) for output in outputs[1:]), run.series(name, outputs[0]))
            monthly_heat = heat_in_watt.groupby(pd.DatetimeIndex(heat_in_watt.index).strftime("%Y-%m")).sum()
            stated = run.monthly[run.monthly_columns[(name, purpose.value)]].astype(float)
            for month, factor in zip(pd.DatetimeIndex(stated.index).strftime("%Y-%m"), stated, strict=True):
                if not monthly_heat.get(month, 0.0) > 0.0:
                    continue
                if pd.isna(factor):
                    without_value.append(f"{month} {purpose.value}")
                elif factor < 1.0:
                    low[f"{month} {purpose.value}"] = round(factor, 2)
        log.judge(
            Checks.COP_OF_MONTHLY_FILE, not low and not without_value,
            Evidence(
                f"{RunData.MONTHLY_FILE} states {len(low)} monthly factors of '{name}' below 1, and lacks {len(without_value)} for months with heat",
                f"Heat over electricity below 1: {low}; without a value: {without_value}", run.path(RunData.MONTHLY_FILE),
            ),
            name,
        )


class KpiNameChecks:
    """Family 2: the KPIs are spelt right, and none that is an amount of energy is negative."""

    #: Misspellings that were seen in KPI names or are likely in them, each with the right spelling.
    MISSPELLED: ClassVar[Mapping[str, str]] = {
        "suffiency": "sufficiency",
        "efficency": "efficiency",
        "temperture": "temperature",
        "consumpion": "consumption",
    }
    #: A KPI in kWh with one of these words is an amount of energy, unless it has one of :attr:`SIGNED` too.
    AMOUNTS: ClassVar["re.Pattern[str]"] = re.compile(
        r"\b(consumption|production|output energy|input energy|from grid|to grid|losses|heat loss|charging energy|discharging energy|unmet)\b"
    )
    SIGNED: ClassVar["re.Pattern[str]"] = re.compile(r"\b(net|balance|difference|change|delta|increase|to or from)\b")
    #: Rounding noise around zero, in the KPI's unit.
    ZERO: ClassVar[float] = 1e-6

    @classmethod
    def run(cls, run: RunData, log: AuditLog) -> None:
        """Judge the spelling of every KPI and the sign of every amount of energy."""
        if run.raw_kpis is None:
            for check in (Checks.KPI_SPELLING, Checks.KPI_NEGATIVE):
                log.skip(check, f"the run has no {RunData.KPI_FILE}")
            return
        kpis = flatten_kpis(run.raw_kpis)
        typos = {key: right for key in kpis for wrong, right in cls.MISSPELLED.items() if wrong in key.lower()}
        path = run.path(RunData.KPI_FILE)
        log.judge(Checks.KPI_SPELLING, not typos, Evidence(f"Misspelt KPI names: {', '.join(typos)}", f"Meant: {', '.join(sorted(set(typos.values())))}", path))
        negative = {
            key: value
            for key, (value, unit, _, name) in kpis.items()
            if value is not None and value < -cls.ZERO and unit in {"Wh", "kWh", "MWh"}
            and cls.AMOUNTS.search(name.lower()) and not cls.SIGNED.search(name.lower())
        }
        log.judge(Checks.KPI_NEGATIVE, not negative, Evidence(f"{len(negative)} amounts of energy are negative", str(negative), path))

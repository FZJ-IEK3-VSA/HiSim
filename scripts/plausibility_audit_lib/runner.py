"""Runs the energy systems the audit is about, the stress scenarios S1 to S5 or every shipped file, and audits each."""

from __future__ import annotations

import datetime
import importlib
import json
import multiprocessing
import re
import time
import traceback
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

from hisim.components.weather import LocationEnum
from hisim.contracts.cost_facts import CostRelevance
from hisim.economics.exports import ExportFileNames
from hisim.economics.serialization import SerializationFileNames
from hisim.economics.tariffs import DatabaseTariffResolver
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.executor import run_energy_system
from hisim.energy_system.loader import load_energy_system
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.renovisor.constants import DesignTemperatures
from hisim.setup_rules.components import CostDeclarationRule
from scripts.plausibility_audit_lib.catalogue import Family
from scripts.plausibility_audit_lib.checks import audit_results_dir
from scripts.plausibility_audit_lib.models import Finding, ScenarioAuditResult, ScenarioSpec, Severity, load_json_optional
from scripts.plausibility_audit_lib.run_data import RunData


class StressScenarios:
    """The five scenarios of ``--run``: shipped files, three of them with a change that stresses one part of HiSim."""

    HEAT_PUMP_HOUSE: ClassVar[str] = "energy_systems/household_heatpump_building_sizer.composed.energy_system.yaml"
    GAS_SOLAR_HOUSE: ClassVar[str] = "energy_systems/household_gas_solar_thermal_building_sizer.composed.energy_system.yaml"
    DISTRICT_HEATING_HOUSE: ClassVar[str] = "energy_systems/household_district_heating_building_sizer.composed.energy_system.yaml"
    AIR_CONDITIONED_HOUSE: ClassVar[str] = "energy_systems/air_conditioner_household_building_sizer.composed.energy_system.yaml"
    #: Seville's outside design temperature in °C, as ``energy_systems/air_conditioned_house.energy_system.yaml`` states it.
    SEVILLE_DESIGN_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 5.7

    @staticmethod
    def _configure(document: Dict[str, Any], component: str, values: Mapping[str, Any]) -> None:
        """Set fields of a component's configuration.

        Raises:
            KeyError: If the file has no such component; the change would add a component without a class otherwise.
        """
        entry = document["components"][component]
        entry["config"] = {**(entry.get("config") or {}), **values}

    @classmethod
    def _move(cls, document: Dict[str, Any], location: LocationEnum, design_temperature_in_celsius: float, building_code: str) -> None:
        """Move the house to another place: its weather, and a building of that country's TABULA archetypes."""
        weather = document["components"]["Weather"]
        del weather["config"]
        weather["constructor"] = {
            "for_location": {"location": location.name, "heating_reference_temperature_in_celsius": design_temperature_in_celsius}
        }
        cls._configure(document, "Building", {"building_code": building_code, "absolute_conditioned_floor_area_in_m2": None})

    @classmethod
    def radiators_and_r32(cls, document: Dict[str, Any]) -> None:
        """Give the heat pump R32, whose compressors stop at 60 °C, and the house radiators for 70/55 °C."""
        heating = document["imports"]["heating"]
        heating["parameters"] = {**(heating.get("parameters") or {}), "refrigerant": "R32"}
        cls._configure(document, "HeatDistributionController", {"heating_system": "RADIATOR", "emitter_design_supply_class": "CONVENTIONAL"})
        cls._configure(document, "HeatDistributionSystem", {"heating_system": "RADIATOR"})

    @classmethod
    def move_to_the_netherlands(cls, document: Dict[str, Any]) -> None:
        """Move the house to Amsterdam, into a Dutch single-family house of 1992 to 2005."""
        cls._move(document, LocationEnum.NL, DesignTemperatures.BY_COUNTRY["NL"], "NL.N.SFH.04.Gen.ReEx.001.001")

    @classmethod
    def move_to_seville(cls, document: Dict[str, Any]) -> None:
        """Move the house to Seville, into the Spanish archetype of the shipped air-conditioned house, and let it air."""
        cls._move(document, LocationEnum.SEVILLE, cls.SEVILLE_DESIGN_TEMPERATURE_IN_CELSIUS, "ES.ME.SFH.04.Gen.ReEx.001.003")
        cls._configure(document, "Building", {"enable_opening_windows": True})
        document["components"]["WindowController"] = {
            "order": 8,
            "class": "hisim.components.window_controller.WindowController",
            "preset": "standard",
            "inputs": ["Weather", "RoomThermostat", "HeatingCurveController", "Building"],
        }
        building_inputs = document["components"]["Building"].setdefault("inputs", [])
        if "WindowController" not in building_inputs:
            building_inputs.append("WindowController")

    @classmethod
    def all(cls) -> Dict[str, ScenarioSpec]:
        """Return the scenarios by their id."""
        specs = (
            ScenarioSpec("S1", "hp_ufh_pv_bat_de", "Air-source heat pump, floor heating 35/28 °C, PV, battery, energy manager", cls.HEAT_PUMP_HOUSE),
            ScenarioSpec("S2", "hp_r32_rad_de", "Air-source heat pump with R32 (60 °C) and radiators 70/55 °C", cls.HEAT_PUMP_HOUSE, cls.radiators_and_r32),
            ScenarioSpec("S3", "gas_solar_strat_de", "Gas boiler, solar collector and layered hot-water cylinder", cls.GAS_SOLAR_HOUSE),
            ScenarioSpec(
                "S4", "district_partload", "District heating at part load in the Netherlands", cls.DISTRICT_HEATING_HOUSE,
                cls.move_to_the_netherlands, country="NL", year=2019,
            ),
            ScenarioSpec(
                "S5", "cooling_summer", "Air conditioner and airing through the windows in Seville", cls.AIR_CONDITIONED_HOUSE,
                cls.move_to_seville, country="ES",
            ),
        )
        return {spec.scenario_id: spec for spec in specs}


def repo_root() -> Path:
    """Return the root directory of the HiSim repository."""
    return Path(__file__).resolve().parents[2]


def discover_shipped_scenarios(root: Optional[Path] = None) -> List[ScenarioSpec]:
    """Return one scenario per file ``energy_systems/*.energy_system.yaml``, named after the file.

    Example: ``energy_systems/basic_household.energy_system.yaml`` is the scenario ``basic_household``.

    Raises:
        FileNotFoundError: If there is none, since an audit of nothing would report no fault.
    """
    base_root = root or repo_root()
    paths = sorted((base_root / "energy_systems").glob("*.energy_system.yaml"))
    if not paths:
        raise FileNotFoundError(f"{base_root / 'energy_systems'} holds no *.energy_system.yaml.")
    names = [path.name.removesuffix(".energy_system.yaml").removesuffix(".composed") for path in paths]
    return [
        ScenarioSpec(name, name, f"Shipped file {path.name}", str(path.relative_to(base_root))) for name, path in zip(names, paths, strict=True)
    ]


def prepare_scenario_yaml(spec: ScenarioSpec, scenario_dir: Path, *, root: Optional[Path] = None) -> Path:
    """Return the energy-system file a scenario runs: the shipped file itself, or a changed copy in ``scenario_dir``.

    Nothing but the scenario's own change differs from the shipped file; its household in particular stays.
    """
    source = (root or repo_root()) / spec.base_yaml_relpath
    if spec.mutate_yaml is None:
        return source
    document = yaml.safe_load(source.read_text(encoding="utf-8"))
    spec.mutate_yaml(document)
    changed = scenario_dir / f"{spec.slug}{'.composed' if '.composed.' in source.name else ''}.energy_system.yaml"
    changed.write_text(yaml.safe_dump(document, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return changed


def check_lifecycle_cost_eligibility(yaml_path: Path) -> Optional[str]:
    """Return why a run of the file cannot compute lifecycle costs, or None when it can.

    ``CostDeclarationRule`` decides, the rule the run itself would stop with. A file with nothing priced in it has no
    costs to compute either.
    """
    loaded = load_energy_system(str(yaml_path))
    if loaded.imports:
        loaded, _ = expand_imports(loaded)
    classes = []
    for component in loaded.components.values():
        module_name, class_name = component.class_path.rsplit(".", 1)
        classes.append(getattr(importlib.import_module(module_name), class_name))
    refused = sorted({cls.__name__ for cls in classes if CostDeclarationRule.refusal(cls) is not None})
    if refused:
        return f"no cost facts for: {', '.join(refused)}"
    if not any(getattr(cls, "cost_relevance", None) is CostRelevance.PRICED for cls in classes):
        return "the energy system has no priced component"
    return None


@dataclass(frozen=True)
class RunOptions:
    """How the audit runs its scenarios.

    Attributes:
        output_root: Gets one directory per scenario.
        days: The simulated days; None is the whole year.
        include_legacy_plots: Also draw the older plots of the post-processing.
        workers: The number of scenarios that run at the same time.
        root: The HiSim repository; None is the one this file lies in.
    """

    output_root: Path
    days: Optional[int] = None
    include_legacy_plots: bool = False
    workers: int = 1
    root: Optional[Path] = None


class SimulationParametersFile:
    """The simulation parameters of an audit run: its year or its first days in steps of 900 s, and the files the audit reads."""

    SECONDS_PER_TIMESTEP: ClassVar[int] = 900
    #: Each option with the files its run must leave behind; without them the checks that read them would only be skipped.
    OPTIONS: ClassVar[Mapping[str, Tuple[str, ...]]] = {
        "COMPUTE_KPIS": (),
        "WRITE_KPIS_TO_JSON": ("all_kpis.json",),
        "EXPORT_ENERGY_BALANCE": ("balance_report.json",),
        "PLOT_SANKEY": ("energy_sankeys/overall.svg",),
        "EXPORT_TO_CSV": (),
        "EXPORT_RESULTS_IN_ONE_FILE": ("all_results.csv",),
        "EXPORT_MONTHLY_RESULTS": ("all_results_monthly.csv",),
    }
    LIFECYCLE_OPTIONS: ClassVar[Mapping[str, Tuple[str, ...]]] = {
        "COMPUTE_LIFECYCLE_COSTS": (
            ExportFileNames.LIFECYCLE_COSTS_FILE_NAME,
            ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME,
            SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME,
        ),
        "LIFECYCLE_COST_REPORT": ("lifecycle_report.html",),
        "LIFECYCLE_COST_AUDIT_HEATMAP": (),
    }
    LEGACY_PLOTS: ClassVar[Tuple[str, ...]] = ("PLOT_LINE", "PLOT_CARPET", "PLOT_SINGLE_DAYS", "PLOT_MONTHLY_BAR_CHARTS")
    #: The overview charts, an option that HiSim gets with the first of them.
    OVERVIEW_CHARTS: ClassVar[str] = "PLOT_SYSTEM_OVERVIEW"
    #: The run's log and what stands in it for an overview chart that failed, with the name of the chart.
    LOG_FILE: ClassVar[str] = "hisim_simulation.log"
    FAILED_OVERVIEW_CHART: ClassVar[re.Pattern[str]] = re.compile(r"The overview chart '(\w+)' failed")

    @classmethod
    def content(cls, spec: ScenarioSpec, options: RunOptions, with_lifecycle_costs: bool) -> Dict[str, Any]:
        """Return the parameters of a scenario's run, as the content of a ``*.simulation.json``."""
        start = datetime.datetime(spec.year, 1, 1)
        end = datetime.datetime(spec.year + 1, 1, 1) if options.days is None else start + datetime.timedelta(days=options.days)
        names = [*cls.OPTIONS, *(cls.LIFECYCLE_OPTIONS if with_lifecycle_costs else ())]
        if cls.OVERVIEW_CHARTS in PostProcessingOptions.__members__:
            names.append(cls.OVERVIEW_CHARTS)
        return {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "seconds_per_timestep": cls.SECONDS_PER_TIMESTEP,
            "country": spec.country,
            "post_processing_options": [*names, *(cls.LEGACY_PLOTS if options.include_legacy_plots else ())],
            "logging_level": 3,
        }

    @classmethod
    def missing_files(cls, results_dir: Path, with_lifecycle_costs: bool) -> List[str]:
        """Return the files a run was asked for and did not write.

        A system in which nothing declares an energy port has no Sankey to draw. An overview chart may be left out for want
        of data, so only one that failed counts; the log names it.
        """
        balance = load_json_optional(results_dir / RunData.BALANCE_FILE) or {}
        options = {name: files for name, files in cls.OPTIONS.items() if name != "PLOT_SANKEY" or balance.get("verdict") != "nothing_declared"}
        expected = [name for files in options.values() for name in files]
        if with_lifecycle_costs:
            expected += [name for files in cls.LIFECYCLE_OPTIONS.values() for name in files]
        log_file = results_dir / cls.LOG_FILE
        failed_charts = cls.FAILED_OVERVIEW_CHART.findall(log_file.read_text(encoding="utf-8")) if log_file.is_file() else []
        return [name for name in expected if not (results_dir / name).is_file()] + [f"the overview chart {chart}" for chart in failed_charts]


class ScenarioRunner:
    """Runs scenarios and audits them; one that fails becomes a P0 finding and leaves the others alone."""

    RUN_FAILED: ClassVar[str] = "simulation_run_failed"
    FILES_MISSING: ClassVar[str] = "requested_files_missing"

    @classmethod
    def run_all(cls, specs: Sequence[ScenarioSpec], options: RunOptions) -> List[ScenarioAuditResult]:
        """Run and audit scenarios in ``options.workers`` processes and return their results in the order of ``specs``.

        Raises:
            FileExistsError: If a scenario's directory exists. An older run's files would be audited with the new ones.
        """
        existing = [str(cls.scenario_dir(spec, options)) for spec in specs if cls.scenario_dir(spec, options).exists()]
        if existing:
            raise FileExistsError(f"{', '.join(existing)} exists already; choose another --output-root or delete it.")
        if options.workers <= 1 or len(specs) <= 1:
            return [cls.run_one(spec, options) for spec in specs]
        context = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(max_workers=min(options.workers, len(specs)), mp_context=context) as pool:
            futures = [pool.submit(cls.run_one, spec, options) for spec in specs]
            results = []
            for spec, future in zip(specs, futures, strict=True):
                try:
                    results.append(future.result())
                except Exception as error:  # pylint: disable=broad-exception-caught
                    # A worker killed by the operating system, out of memory for instance, takes the other running ones along.
                    results.append(cls._failed(spec, options, error, 0.0))
        return results

    @staticmethod
    def scenario_dir(spec: ScenarioSpec, options: RunOptions) -> Path:
        """Return the directory of a scenario's run, ``S4_district_partload`` or the name of the shipped file."""
        name = spec.slug if spec.slug == spec.scenario_id else f"{spec.scenario_id}_{spec.slug}"
        return options.output_root.resolve() / name

    @classmethod
    def run_one(cls, spec: ScenarioSpec, options: RunOptions) -> ScenarioAuditResult:
        """Run one scenario and audit its results; any error on the way is a finding of the scenario."""
        started = time.perf_counter()
        try:
            result = cls._run_and_audit(spec, options)
        except Exception as error:  # pylint: disable=broad-exception-caught
            return cls._failed(spec, options, error, time.perf_counter() - started)
        result.elapsed_seconds = time.perf_counter() - started
        return result

    @classmethod
    def _run_and_audit(cls, spec: ScenarioSpec, options: RunOptions) -> ScenarioAuditResult:
        """Run one scenario and audit what it wrote, also when the run stopped after it wrote its results.

        An error of the cost engine, for instance, comes after the balance and the KPIs; the scenario then has the error
        as a finding and its other checks all the same.
        """
        scenario_dir = cls.scenario_dir(spec, options)
        results_dir = scenario_dir / "results"
        scenario_dir.mkdir(parents=True)
        yaml_path = prepare_scenario_yaml(spec, scenario_dir, root=options.root)
        lifecycle_skipped_reason = check_lifecycle_cost_eligibility(yaml_path)
        with_lifecycle_costs = lifecycle_skipped_reason is None
        parameters_path = scenario_dir / "audit.simulation.json"
        parameters_path.write_text(json.dumps(SimulationParametersFile.content(spec, options, with_lifecycle_costs), indent=2), encoding="utf-8")
        run_findings = []
        try:
            run_energy_system(
                str(yaml_path),
                str(parameters_path),
                result_directory=str(results_dir),
                tariff_resolver=DatabaseTariffResolver() if with_lifecycle_costs else None,
            )
        except Exception as error:  # pylint: disable=broad-exception-caught
            if not (results_dir / RunData.BALANCE_FILE).is_file():
                raise
            run_findings.append(cls._failure(spec, options, error))
        missing = SimulationParametersFile.missing_files(results_dir, with_lifecycle_costs)
        if missing and not run_findings:
            summary = f"The run did not write {', '.join(missing)}, which its options ask for"
            detail = "The checks that read them are skipped. The run's log says why."
            run_findings.append(cls._finding(spec, cls.FILES_MISSING, summary, detail, str(results_dir)))
        return audit_results_dir(
            results_dir, scenario_id=spec.scenario_id, lifecycle_skipped_reason=lifecycle_skipped_reason, run_findings=run_findings
        )

    @staticmethod
    def _finding(spec: ScenarioSpec, check_id: str, summary: str, detail: str, path: str) -> Finding:
        """Return a P0 finding about the run itself."""
        return Finding(Severity.P0, Family.BALANCE, check_id, summary, detail, path, spec.scenario_id)

    @classmethod
    def _failure(cls, spec: ScenarioSpec, options: RunOptions, error: Exception) -> Finding:
        """Return the P0 finding of an error, with its message and the end of its trace."""
        message = " ".join(str(error).split())
        trace = "".join(traceback.format_exception(error)[-3:]).strip()
        summary = f"The run or its audit failed with {type(error).__name__}: {message[:500]}"
        return cls._finding(spec, cls.RUN_FAILED, summary, trace, str(cls.scenario_dir(spec, options)))

    @classmethod
    def _failed(cls, spec: ScenarioSpec, options: RunOptions, error: Exception, elapsed_seconds: float) -> ScenarioAuditResult:
        """Return the result of a scenario without results: the finding of its error alone."""
        scenario_dir = str(cls.scenario_dir(spec, options))
        finding = cls._failure(spec, options, error)
        status = {family: "FAIL (1 P0)" if family == Family.BALANCE else "N/A" for family, _ in Family.TITLES}
        return ScenarioAuditResult(spec.scenario_id, scenario_dir, scenario_dir, findings=[finding], family_status=status, elapsed_seconds=elapsed_seconds)


def select_scenarios(scenario_ids: Sequence[str]) -> List[ScenarioSpec]:
    """Return the stress scenarios of the given ids, each once.

    Raises:
        ValueError: If an id is none of S1 to S5.
    """
    known = StressScenarios.all()
    wanted = list(dict.fromkeys(name.upper() for name in scenario_ids))
    unknown = [name for name in wanted if name not in known]
    if unknown:
        raise ValueError(f"Unknown scenario {', '.join(unknown)}; there are {', '.join(known)}.")
    return [known[name] for name in wanted]

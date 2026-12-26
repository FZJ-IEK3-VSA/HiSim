"""Curated 5-scenario and all-shipped runner for HiSim plausibility audits."""

from __future__ import annotations

import copy
import datetime
import importlib
import json
import multiprocessing
import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml

from scripts.plausibility_audit_lib.checks import audit_results_dir
from scripts.plausibility_audit_lib.models import Finding, ScenarioAuditResult, ScenarioSpec


def _mutate_s2_r32_radiators(doc: Dict[str, Any]) -> None:
    """Configure S2: R32 refrigerant (60 °C compressor limit) + 70/55 °C radiators."""
    imports = doc.setdefault("imports", {})
    heating = imports.setdefault("heating", {})
    params = dict(heating.get("parameters") or {})
    params["refrigerant"] = "R32"
    heating["parameters"] = params

    comps = doc.setdefault("components", {})
    hdsc = comps.setdefault("HeatDistributionController", {})
    hdsc_cfg = dict(hdsc.get("config") or {})
    hdsc_cfg["heating_system"] = "RADIATOR"
    hdsc_cfg["emitter_design_supply_class"] = "CONVENTIONAL"
    hdsc["config"] = hdsc_cfg

    hds = comps.setdefault("HeatDistributionSystem", {})
    hds_cfg = dict(hds.get("config") or {})
    hds_cfg["heating_system"] = "RADIATOR"
    hds["config"] = hds_cfg


def _mutate_s5_cooling_enabled(doc: Dict[str, Any]) -> None:
    """Configure S5: enable active cooling on the heat distribution circuit."""
    comps = doc.setdefault("components", {})
    hdsc = comps.setdefault("HeatDistributionController", {})
    hdsc_cfg = dict(hdsc.get("config") or {})
    hdsc_cfg["cooling_enabled"] = True
    hdsc["config"] = hdsc_cfg


SCENARIOS: Dict[str, ScenarioSpec] = {
    "S1": ScenarioSpec(
        scenario_id="S1",
        slug="hp_ufh_pv_bat_de",
        description="Air-source HP + UFH 35/28 °C + PV + Battery + EMS (DE)",
        base_yaml_relpath="energy_systems/household_heatpump_building_sizer.composed.energy_system.yaml",
        mutate_yaml=None,
    ),
    "S2": ScenarioSpec(
        scenario_id="S2",
        slug="hp_r32_rad_de",
        description="Air-source HP (R32, 60 °C limit) + 70/55 °C radiators (DE)",
        base_yaml_relpath="energy_systems/household_heatpump_building_sizer.composed.energy_system.yaml",
        mutate_yaml=_mutate_s2_r32_radiators,
    ),
    "S3": ScenarioSpec(
        scenario_id="S3",
        slug="gas_solar_strat_de",
        description="Condensing gas boiler + solar thermal + stratified DHW cylinder (DE)",
        base_yaml_relpath="energy_systems/household_gas_solar_thermal_building_sizer.composed.energy_system.yaml",
        mutate_yaml=None,
    ),
    "S4": ScenarioSpec(
        scenario_id="S4",
        slug="district_partload",
        description="District heating + part-load + PV/Battery/EMS",
        base_yaml_relpath="energy_systems/household_district_heating_building_sizer.composed.energy_system.yaml",
        mutate_yaml=None,
    ),
    "S5": ScenarioSpec(
        scenario_id="S5",
        slug="cooling_summer",
        description="Heat pump with cooling_enabled=true (active summer cooling)",
        base_yaml_relpath="energy_systems/household_heatpump_building_sizer.composed.energy_system.yaml",
        mutate_yaml=_mutate_s5_cooling_enabled,
    ),
}


def repo_root() -> Path:
    """Return the HiSim repository root directory."""
    return Path(__file__).resolve().parents[2]


def _scenario_slug_from_filename(path: Path) -> str:
    """Convert ``foo.composed.energy_system.yaml`` or ``foo.energy_system.yaml`` to ``foo``."""
    name = path.name
    for suffix in (".composed.energy_system.yaml", ".energy_system.yaml"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return path.stem


def discover_shipped_scenarios(root: Optional[Path] = None) -> List[ScenarioSpec]:
    """Auto-discover all shipped ``energy_systems/*.energy_system.yaml`` setups."""
    base_root = root or repo_root()
    es_dir = base_root / "energy_systems"
    specs: List[ScenarioSpec] = []
    for yaml_path in sorted(es_dir.glob("*.energy_system.yaml")):
        slug = _scenario_slug_from_filename(yaml_path)
        rel = str(yaml_path.relative_to(base_root))
        specs.append(
            ScenarioSpec(
                scenario_id=slug,
                slug=slug,
                description=f"Shipped setup {yaml_path.name}",
                base_yaml_relpath=rel,
                mutate_yaml=None,
            )
        )
    return specs


def prepare_scenario_yaml(
    spec: ScenarioSpec,
    dest_path: Path,
    *,
    root: Optional[Path] = None,
    use_predefined_profile: Optional[bool] = None,
) -> Path:
    """Load the scenario's base YAML, apply offline LPG and scenario overrides, and write ``dest_path``."""
    base_root = root or repo_root()
    source_path = base_root / spec.base_yaml_relpath
    raw = yaml.safe_load(source_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping in {source_path}")
    doc = copy.deepcopy(raw)

    offline = (not bool(os.environ.get("RENOVISOR_LPG_KEY"))) if use_predefined_profile is None else use_predefined_profile
    if offline:
        components = doc.get("components")
        if isinstance(components, dict):
            for _cname, comp in components.items():
                if not isinstance(comp, dict):
                    continue
                cls_name = str(comp.get("class") or "")
                cfg = comp.get("config")
                is_lpg = "LpgHousehold" in cls_name or "UtspLpgConnector" in cls_name
                if isinstance(cfg, dict) and cfg.get("data_acquisition_mode") == "USE_COMPUTED_PROFILE":
                    new_cfg = dict(cfg)
                    new_cfg["data_acquisition_mode"] = "USE_PREDEFINED_PROFILE"
                    comp["config"] = new_cfg
                elif is_lpg and isinstance(cfg, dict) and "data_acquisition_mode" in cfg and cfg.get("data_acquisition_mode") != "USE_PREDEFINED_PROFILE":
                    new_cfg = dict(cfg)
                    new_cfg["data_acquisition_mode"] = "USE_PREDEFINED_PROFILE"
                    comp["config"] = new_cfg

    if spec.mutate_yaml is not None:
        spec.mutate_yaml(doc)

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return dest_path


def _resolve_component_class(dotted_path: str) -> Optional[type]:
    """Import and return a component class from its ``module.ClassName`` dotted path."""
    if "." not in dotted_path:
        return None
    mod_name, cls_name = dotted_path.rsplit(".", 1)
    try:
        mod = importlib.import_module(mod_name)
        cls = getattr(mod, cls_name, None)
        return cls if isinstance(cls, type) else None
    except Exception:
        return None


def check_lifecycle_cost_eligibility(yaml_path: Path, *, root: Optional[Path] = None) -> Optional[str]:
    """Return ``None`` if ``yaml_path`` is eligible for lifecycle costs, else a skip reason."""
    from hisim.contracts.cost_facts import CostRelevance
    from hisim.energy_system.assemblies.expansion import expand_imports
    from hisim.energy_system.loader import load_energy_system
    from hisim.setup_rules.components import CostDeclarationRule

    prev_cwd = Path.cwd()
    try:
        os.chdir(root or repo_root())
        loaded = load_energy_system(str(yaml_path))
        if loaded.imports:
            loaded, _ = expand_imports(loaded)
    except Exception as exc:
        return f"Could not inspect setup for lifecycle eligibility ({type(exc).__name__}: {exc})"
    finally:
        os.chdir(prev_cwd)

    refused: List[str] = []
    priced_count = 0
    has_building = False
    for comp in loaded.components.values():
        cls = _resolve_component_class(comp.class_path)
        if cls is None:
            refused.append(comp.class_path.rsplit(".", 1)[-1])
            continue
        if cls.__name__ == "Building":
            has_building = True
        if CostDeclarationRule.refusal(cls) is not None:
            if cls.__name__ not in refused:
                refused.append(cls.__name__)
        if getattr(cls, "cost_relevance", CostRelevance.UNDECLARED) is CostRelevance.PRICED:
            priced_count += 1

    if refused:
        return f"Unpriced or undeclared component classes: {', '.join(sorted(refused))}"
    if not has_building or priced_count == 0:
        return "Setup has no priced building energy assets"
    return None


def build_simulation_parameters_dict(
    *,
    days: Optional[int] = None,
    include_legacy_plots: bool = False,
    include_lifecycle_costs: bool = True,
    start_year: int = 2021,
    seconds_per_timestep: int = 900,
) -> Dict[str, Any]:
    """Build a simulation parameters JSON dictionary for an audit scenario run."""
    from hisim.postprocessingoptions import PostProcessingOptions

    start = datetime.datetime(start_year, 1, 1, 0, 0, 0)
    end = start + datetime.timedelta(days=days) if days is not None else datetime.datetime(start_year + 1, 1, 1, 0, 0, 0)

    options: List[str] = [
        "COMPUTE_KPIS",
        "WRITE_KPIS_TO_JSON",
        "EXPORT_ENERGY_BALANCE",
        "PLOT_SANKEY",
        "EXPORT_TO_CSV",
        "EXPORT_RESULTS_IN_ONE_FILE",
        "EXPORT_MONTHLY_RESULTS",
    ]
    if include_lifecycle_costs:
        options.extend(["COMPUTE_LIFECYCLE_COSTS", "LIFECYCLE_COST_REPORT", "LIFECYCLE_COST_AUDIT_HEATMAP"])
    if hasattr(PostProcessingOptions, "PLOT_SYSTEM_OVERVIEW"):
        options.append("PLOT_SYSTEM_OVERVIEW")
    if include_legacy_plots:
        options.extend(["PLOT_LINE", "PLOT_CARPET", "PLOT_SINGLE_DAYS", "PLOT_MONTHLY_BAR_CHARTS"])

    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "seconds_per_timestep": seconds_per_timestep,
        "post_processing_options": options,
        "logging_level": 3,
        "skip_finished_results": False,
        "log_connections": False,
    }


def _is_lifecycle_error(exc: Exception) -> bool:
    """Return True if ``exc`` indicates an economics/lifecycle cost refusal rather than a physics crash."""
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    keywords = ("cost", "lifecycle", "tariff", "subsidy", "economic", "unpriceable", "undeclaredcost")
    return any(kw in name or kw in msg for kw in keywords)


def run_scenario(
    spec: ScenarioSpec,
    output_root: Path,
    *,
    days: Optional[int] = None,
    include_legacy_plots: bool = False,
    root: Optional[Path] = None,
) -> Tuple[Path, ScenarioAuditResult]:
    """Execute one scenario end-to-end and run deterministic plausibility checks on its output."""
    from hisim.economics.tariffs import DatabaseTariffResolver
    from hisim.energy_system.executor import run_energy_system

    t0 = time.perf_counter()
    base_root = root or repo_root()
    scenario_dir = output_root.resolve() / f"{spec.scenario_id}_{spec.slug}" if spec.scenario_id != spec.slug else output_root.resolve() / spec.slug
    results_dir = scenario_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    yaml_suffix = ".composed.energy_system.yaml" if spec.base_yaml_relpath.endswith(".composed.energy_system.yaml") else ".energy_system.yaml"
    yaml_path = prepare_scenario_yaml(
        spec,
        scenario_dir / f"{spec.slug}{yaml_suffix}",
        root=base_root,
    )

    lifecycle_skipped_reason = check_lifecycle_cost_eligibility(yaml_path, root=base_root)
    include_lc = lifecycle_skipped_reason is None

    def _execute(with_lifecycle: bool) -> None:
        sim_params = build_simulation_parameters_dict(
            days=days,
            include_legacy_plots=include_legacy_plots,
            include_lifecycle_costs=with_lifecycle,
        )
        sim_params_path = scenario_dir / "audit.simulation.json"
        sim_params_path.write_text(json.dumps(sim_params, indent=2), encoding="utf-8")
        prev_cwd = Path.cwd()
        try:
            os.chdir(base_root)
            run_energy_system(
                str(yaml_path),
                str(sim_params_path),
                result_directory=str(results_dir),
                tariff_resolver=DatabaseTariffResolver() if with_lifecycle else None,
            )
        finally:
            os.chdir(prev_cwd)

    run_error: Optional[Exception] = None
    try:
        _execute(include_lc)
    except Exception as exc:
        if include_lc and _is_lifecycle_error(exc):
            lifecycle_skipped_reason = f"Lifecycle cost run refused ({type(exc).__name__}: {str(exc)[:180]})"
            try:
                _execute(False)
            except Exception as retry_exc:
                run_error = retry_exc
        else:
            run_error = exc

    if run_error is not None:
        fail_finding = Finding(
            severity="P0",
            family="balance_integrity",
            check_id="simulation_run_failed",
            summary=f"Simulation failed with {type(run_error).__name__}: {str(run_error)[:200]}",
            detail=str(run_error),
            evidence_path=str(yaml_path),
            scenario_id=spec.scenario_id,
        )
        result = ScenarioAuditResult(
            scenario_id=spec.scenario_id,
            results_dir=str(results_dir),
            csv_dir=str(results_dir),
            findings=[fail_finding],
            family_status={
                "balance_integrity": "FAIL (1 P0)",
                "cross_file_consistency": "N/A",
                "sizing_plausibility": "N/A",
                "thermal_comfort": "N/A",
                "lifecycle_economics": "SKIP" if lifecycle_skipped_reason else "N/A",
            },
            lifecycle_skipped_reason=lifecycle_skipped_reason,
            elapsed_seconds=time.perf_counter() - t0,
        )
        return results_dir, result

    audit_result = audit_results_dir(results_dir, scenario_id=spec.scenario_id)
    audit_result.lifecycle_skipped_reason = lifecycle_skipped_reason
    if lifecycle_skipped_reason is not None:
        audit_result.family_status["lifecycle_economics"] = "SKIP"
    return results_dir, audit_result


def _run_scenario_worker(
    args: Tuple[str, str, str, str, Optional[str], str, Optional[int], bool, str],
) -> ScenarioAuditResult:
    """Top-level spawn-safe worker wrapper for parallel scenario execution."""
    scenario_id, slug, description, base_yaml_relpath, preset_key, output_root_str, days, include_legacy_plots, root_str = args
    spec = SCENARIOS[preset_key] if preset_key is not None and preset_key in SCENARIOS else ScenarioSpec(
        scenario_id=scenario_id,
        slug=slug,
        description=description,
        base_yaml_relpath=base_yaml_relpath,
        mutate_yaml=None,
    )
    _, result = run_scenario(
        spec,
        Path(output_root_str),
        days=days,
        include_legacy_plots=include_legacy_plots,
        root=Path(root_str),
    )
    return result


def run_scenario_specs(
    specs: Sequence[ScenarioSpec],
    output_root: Path,
    *,
    days: Optional[int] = None,
    include_legacy_plots: bool = False,
    workers: int = 1,
    root: Optional[Path] = None,
) -> List[ScenarioAuditResult]:
    """Run and audit a sequence of ``ScenarioSpec`` objects sequentially or in parallel."""
    base_root = root or repo_root()
    if workers <= 1 or len(specs) <= 1:
        return [
            run_scenario(spec, output_root, days=days, include_legacy_plots=include_legacy_plots, root=base_root)[1]
            for spec in specs
        ]

    max_workers = max(1, min(int(workers), len(specs)))
    ctx = multiprocessing.get_context("spawn")
    ordered: Dict[int, ScenarioAuditResult] = {}
    with ProcessPoolExecutor(max_workers=max_workers, mp_context=ctx) as pool:
        future_to_idx = {}
        for idx, spec in enumerate(specs):
            preset_key = spec.scenario_id if spec.scenario_id in SCENARIOS and SCENARIOS[spec.scenario_id] is spec else None
            payload = (
                spec.scenario_id,
                spec.slug,
                spec.description,
                spec.base_yaml_relpath,
                preset_key,
                str(output_root.resolve()),
                days,
                include_legacy_plots,
                str(base_root.resolve()),
            )
            future_to_idx[pool.submit(_run_scenario_worker, payload)] = idx
        for fut in as_completed(future_to_idx):
            ordered[future_to_idx[fut]] = fut.result()
    return [ordered[i] for i in range(len(specs))]


def run_scenarios(
    scenario_ids: Sequence[str],
    output_root: Path,
    *,
    days: Optional[int] = None,
    include_legacy_plots: bool = False,
    workers: int = 1,
    root: Optional[Path] = None,
) -> List[ScenarioAuditResult]:
    """Run and audit a sequence of scenario IDs from ``SCENARIOS``."""
    specs: List[ScenarioSpec] = []
    for sid in scenario_ids:
        key = sid.upper()
        if key not in SCENARIOS:
            valid = ", ".join(sorted(SCENARIOS))
            raise ValueError(f"Unknown scenario '{sid}'. Valid scenarios: {valid}")
        specs.append(SCENARIOS[key])
    return run_scenario_specs(
        specs,
        output_root,
        days=days,
        include_legacy_plots=include_legacy_plots,
        workers=workers,
        root=root,
    )

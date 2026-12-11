"""The module groups of the seams design and the allowed dependency graph; shared by the measurement and the diagrams."""
from __future__ import annotations

# module group -> the hisim modules / packages it holds (a package name covers every module below it)
GROUPS = {
    "config": ["hisim.config"],
    "leaves": ["hisim.loadtypes", "hisim.units", "hisim.log", "hisim.utils", "hisim.hydronics", "hisim"],
    "parameters": ["hisim.simulationparameters", "hisim.postprocessingoptions", "hisim.simulation_day", "hisim.window_offset",
                   "hisim.hisim_commit"],
    "infrastructure": ["hisim.caching", "hisim.write_guard", "hisim.result_path_provider", "hisim.calculation_scope",
                       "hisim.calculation_progress"],
    "component_model": ["hisim.component", "hisim.dynamic_component", "hisim.energy_port", "hisim.sim_repository", "hisim.part_load",
                        "hisim.explicit_state_controller", "hisim.fluid_loops"],
    "shared": ["hisim.subcomponents"],  # v4: hisim/components/shared/, today's content is hisim.subcomponents
    "components": ["hisim.components"],
    "simulator": ["hisim.simulator", "hisim.component_wrapper", "hisim.evaluation_order"],
    "energy_system": ["hisim.energy_system"],
    "setup_rules": ["hisim.setup_rules"],
    "postprocessing": ["hisim.postprocessing"],
    "economics": ["hisim.economics"],
    "cli": ["hisim.cli", "hisim.cli_exit", "hisim.cli_grouping", "hisim.cli_render", "hisim.cli_setup_rules", "hisim.hisim_main",
            "hisim.hisim_with_profiler", "hisim.project_code_overview_generator"],
    "building_sizer_utils": ["hisim.building_sizer_utils", "hisim.system_setup_configuration"],
    "renovisor": ["hisim.renovisor"],
}
# `contracts` is new: it holds nothing today. The measured edges to the modules that move into it are attributed to the
# group they sit in today (postprocessing for kpi_structure/kpi_address, economics for facts, component_model for energy_port).

# the allowed dependency graph: group -> groups it may import (the design of the cards)
ALLOWED = {
    "leaves": set(),
    "infrastructure": {"leaves"},
    "parameters": {"leaves", "infrastructure"},
    "config": {"leaves"},
    "contracts": {"leaves", "config", "parameters"},
    "shared": {"leaves", "config"},
    "component_model": {"leaves", "config", "parameters", "contracts", "infrastructure"},
    "components": {"leaves", "config", "parameters", "contracts", "infrastructure", "component_model", "shared"},
    "postprocessing": {"leaves", "parameters", "contracts", "infrastructure"},
    "economics": {"leaves", "parameters", "contracts", "infrastructure"},
    "simulator": {"leaves", "config", "parameters", "contracts", "infrastructure", "component_model", "postprocessing", "economics"},
    "setup_rules": {"leaves", "config", "parameters", "contracts", "component_model", "postprocessing"},
    "energy_system": {"leaves", "config", "parameters", "contracts", "infrastructure", "component_model", "simulator", "setup_rules"},
    "building_sizer_utils": {"leaves", "config", "parameters", "components"},
    "cli": {"leaves", "config", "parameters", "contracts", "infrastructure", "component_model", "simulator", "energy_system",
            "setup_rules", "postprocessing", "economics"},
    "renovisor": {"leaves", "config", "parameters", "contracts", "infrastructure", "component_model", "components",
                  "energy_system", "economics", "postprocessing"},  # v4: runs through energy_system, not the simulator (choice)
}
# hidden-import registries: a group that loads classes by dotted path at run time, exempt from the static rule for that target
REGISTRIES = {("energy_system", "components"): "the class loader binds the class an energy-system file names",
              ("setup_rules", "setup_rules"): "the rules registry discovers rule modules by name",
              ("cli", "components"): "describe <class> imports the class it is asked about"}
FOUNDATION = ["leaves", "infrastructure", "parameters", "config", "contracts"]


def group_of(module: str) -> str:
    """The group a hisim module belongs to; raises for an unknown module."""
    best = None
    for group, roots in GROUPS.items():
        for root in roots:
            if module == root or module.startswith(root + "."):
                if best is None or len(root) > len(best[1]):
                    best = (group, root)
    if best is None:
        raise KeyError(module)
    return best[0]


def topological_order() -> list[str]:
    """The allowed graph's order, bottom first; raises if the graph has a cycle."""
    remaining = {g: set(d) for g, d in ALLOWED.items()}
    order: list[str] = []
    while remaining:
        ready = sorted(g for g, deps in remaining.items() if not deps - set(order))
        if not ready:
            raise ValueError(f"cycle among {sorted(remaining)}")
        order.extend(ready)
        for g in ready:
            del remaining[g]
    return order

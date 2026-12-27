"""The explicit catalogue of core setup rules (component, energy-port, fluid-loop, meter, and result rules).

Document-level rules of the declarative energy-system format live in :mod:`hisim.energy_system.rules`
(``DOCUMENT_RULES``) and combine with :data:`CORE_RULES` via ``ALL_RULES = CORE_RULES + DOCUMENT_RULES``.
"""

from hisim.setup_rules import components, energy_ports, fluid_loops, meters, results
from hisim.setup_rules.registry import RuleCatalogue

#: Every core setup rule in ``hisim/setup_rules/`` (system-level BUILD and AFTER_RUN rules).
CORE_RULES: RuleCatalogue = RuleCatalogue.from_modules(
    components,
    energy_ports,
    fluid_loops,
    meters,
    results,
)

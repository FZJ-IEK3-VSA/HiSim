"""The declarative energy-system setup rules and their explicit rule catalogues.

``DOCUMENT_RULES`` holds the five document-level families (``document``, ``bindings``, ``sizing``,
``wiring``, ``assemblies``). ``ALL_RULES`` combines :data:`hisim.setup_rules.catalogue.CORE_RULES`
and :data:`DOCUMENT_RULES` into the complete catalogue used by the CLI, energy-system drivers, and
overview tests without any module-level mutable registration state.
"""

from hisim.energy_system.rules import assemblies, bindings, document, sizing, wiring
from hisim.setup_rules.catalogue import CORE_RULES
from hisim.setup_rules.registry import RuleCatalogue

#: Every document-level setup rule in ``hisim/energy_system/rules/``.
DOCUMENT_RULES: RuleCatalogue = RuleCatalogue.from_modules(
    document,
    bindings,
    sizing,
    wiring,
    assemblies,
)

#: The complete setup-rule catalogue: core system rules plus declarative document rules.
ALL_RULES: RuleCatalogue = CORE_RULES + DOCUMENT_RULES

__all__ = ["ALL_RULES", "DOCUMENT_RULES"]

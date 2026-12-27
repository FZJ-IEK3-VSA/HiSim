"""Frozen economics-input contract crossing the simulator -> economics seam (hisim-seam-economics-input-5d07).

The simulator freezes one :class:`EconomicsInput` at the end of a simulation run from each component's
economics-relevant metadata, declared cost facts, declared energy-flow facts, resolved scalar config fields,
output-column class constants, and tariff capacity-billing interval (:class:`ComponentEconomicsRecord`), together
with the frozen output declarations (:class:`~hisim.contracts.run_record.ComponentOutputRecord`), the run's
per-timestep results frame, the energy balance's :class:`~hisim.contracts.port_energies.PortEnergies`, and the
frozen :class:`~hisim.contracts.run_record.RunParameters`.

In a simulation run ``hisim.economics`` reads only this record and touches no live ``Component``,
``ComponentWrapper``, ``ComponentOutput``, or ``ConfigBase`` instance.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Optional, Tuple

import pandas as pd

from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_facts import ComponentCostFacts, CostRelevance, EnergyFlowFacts
from hisim.contracts.kpi_structure import KpiSource
from hisim.contracts.port_energies import PortEnergies
from hisim.contracts.run_record import ComponentOutputRecord, RunParameters


@dataclass(frozen=True)
class ComponentEconomicsRecord:
    """Frozen plain-data snapshot of one simulated component's economics-relevant declarations and scalars.

    Built by :class:`~hisim.simulator.Simulator` at the end of a run so that ``hisim.economics.adapter`` and
    ``hisim.economics.bridge`` never touch live ``Component``, ``ComponentWrapper``, or ``ConfigBase`` objects.

    Attributes:
        component_name: The component's unique runtime name (cost subject key).
        class_name: The component class's ``__name__``.
        class_module: The component class's ``__module__``, used in undeclared-class error messages.
        cost_relevance: The class's declared :class:`~hisim.contracts.cost_facts.CostRelevance`.
        kpi_source: The structured :class:`~hisim.contracts.kpi_structure.KpiSource` address of the component.
        declared_cost_facts: Facts returned by the component's own ``get_cost_facts()`` hook, or ``None``.
        declared_cost_facts_error: Error text if ``get_cost_facts()`` raised :class:`CostDataError`.
        declared_energy_flow_facts: Flows returned by ``get_energy_flow_facts()``, or ``None``.
        declared_energy_flow_facts_error: Error text if ``get_energy_flow_facts()`` raised :class:`CostDataError`.
        config_scalars: Resolved plain scalar and enum configuration fields as ``(name, value)`` pairs.
        output_constants: Public string class constants of the component class as ``(constant_name, column_name)`` pairs.
        capacity_billing_interval: Optional ``(carrier, billing_interval_in_minutes)`` read from a tariff provider's
            contract.
        declared_weather_years: Sorted calendar years declared by a weather component's data file, ``()`` for a
            weather component whose source declares no readable year (e.g. DWD TRY or EPW), or ``None`` for
            non-weather components.
    """

    component_name: str
    class_name: str
    class_module: str
    cost_relevance: CostRelevance
    kpi_source: KpiSource
    declared_cost_facts: Optional[ComponentCostFacts] = None
    declared_cost_facts_error: Optional[str] = None
    declared_energy_flow_facts: Optional[EnergyFlowFacts] = None
    declared_energy_flow_facts_error: Optional[str] = None
    config_scalars: Tuple[Tuple[str, Any], ...] = ()
    output_constants: Tuple[Tuple[str, str], ...] = ()
    capacity_billing_interval: Optional[Tuple[EnergyCarrier, int]] = None
    declared_weather_years: Optional[Tuple[int, ...]] = None

    def config_view(self) -> SimpleNamespace:
        """Return a plain attribute bag over this component's frozen configuration.

        It holds the plain fields of the configuration and its plain public properties, for example the
        ``nominal_cooling_power_in_watt`` an air conditioner works out from its rating points. A list or a nested
        configuration is left out; reading one raises an ``AttributeError``.
        """
        return SimpleNamespace(**dict(self.config_scalars))

    def output_constant(self, constant_name: str) -> Optional[str]:
        """Return the frozen output-column constant declared by this component's class, or ``None``."""
        for name, value in self.output_constants:
            if name == constant_name:
                return value
        return None


@dataclass(frozen=True)
class EconomicsInput:
    """Frozen record of one finished simulation run handed from the simulator to the lifecycle cost engine.

    Built by :class:`~hisim.simulator.Simulator` after post-processing finishes so the lifecycle cost engine
    reads only frozen contract types, the results frame, and the energy balance's :class:`PortEnergies`.

    Attributes:
        results: Per-timestep simulation results frame, column-aligned with :attr:`outputs`.
        outputs: Frozen output declarations in column order.
        components: Frozen per-component economics records in registration order.
        run_parameters: Frozen simulation parameters (dates, resolution, result directory, country, failure policy).
        port_energies: Energy-balance port energies, loop tags, and meter exchanges.
        economic_parameters: Optional setup-attached ``EconomicParameters`` (typed ``Any`` to keep contracts isolated).
        economic_context: Optional setup-attached ``EconomicContext`` (typed ``Any`` to keep contracts isolated).
        generate_report: Whether ``LIFECYCLE_COST_REPORT`` was requested.
        audit_heatmap: Whether ``LIFECYCLE_COST_AUDIT_HEATMAP`` was requested.
    """

    results: pd.DataFrame
    outputs: Tuple[ComponentOutputRecord, ...]
    components: Tuple[ComponentEconomicsRecord, ...]
    run_parameters: RunParameters
    port_energies: PortEnergies
    economic_parameters: Optional[Any] = None
    economic_context: Optional[Any] = None
    generate_report: bool = False
    audit_heatmap: bool = False

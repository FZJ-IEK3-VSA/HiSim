"""Tests of sizing where a contribution is itself computed from another configuration's fact.

Such a configuration can be finished with its own fields and still wait to contribute, which no fixture of
``tests/test_sizing_engine.py`` does.
"""

from dataclasses import dataclass
from typing import Any, ClassVar, Dict

import pytest
from dataclasses_json import dataclass_json

from hisim.config import ComponentID, ConfigBase, ConfigSizingError, FactContribution, Sizable, Size, SizingFactEngine, sized_field


def _flow_from_power(config: Any, ctx: Any) -> Dict[str, float]:
    """Computes the mass flow that carries the boiler's power."""
    del config
    return {"water_mass_flow_rate_in_kg_per_second": ctx.maximal_thermal_power_in_watt / 20_000.0}


def _power_from_flow(config: Any, ctx: Any) -> Dict[str, float]:
    """Computes the power that the mass flow carries."""
    del config
    return {"maximal_thermal_power_in_watt": ctx.water_mass_flow_rate_in_kg_per_second * 20_000.0}


@dataclass_json
@dataclass
class _DistributionConfig(ConfigBase):
    """A fixture with nothing to size, whose contributed mass flow is computed from the boiler's power."""

    MAIN_CLASS: ClassVar[str] = "tests.test_sizing_contribution_reads._Distribution"
    SIZING_CONTRIBUTIONS = (
        FactContribution(
            facts=("water_mass_flow_rate_in_kg_per_second",), reads=("maximal_thermal_power_in_watt",), compute=_flow_from_power
        ),
    )

    component_id: ComponentID


@dataclass_json
@dataclass
class _BoilerConfig(ConfigBase):
    """A fixture boiler contributing its fixed power."""

    MAIN_CLASS: ClassVar[str] = "tests.test_sizing_contribution_reads._Boiler"
    SIZING_CONTRIBUTIONS = (
        FactContribution(
            facts=("maximal_thermal_power_in_watt",), compute=lambda config, ctx: {"maximal_thermal_power_in_watt": 10_000.0}
        ),
    )

    component_id: ComponentID


@dataclass_json
@dataclass
class _FlowBoilerConfig(ConfigBase):
    """A fixture boiler whose contributed power is computed from the distribution's mass flow, which closes a cycle."""

    MAIN_CLASS: ClassVar[str] = "tests.test_sizing_contribution_reads._FlowBoiler"
    SIZING_CONTRIBUTIONS = (
        FactContribution(
            facts=("maximal_thermal_power_in_watt",), reads=("water_mass_flow_rate_in_kg_per_second",), compute=_power_from_flow
        ),
    )

    component_id: ComponentID


@dataclass_json
@dataclass
class _PumpConfig(ConfigBase):
    """A fixture pump sized from the distribution's mass flow."""

    MAIN_CLASS: ClassVar[str] = "tests.test_sizing_contribution_reads._Pump"

    component_id: ComponentID
    flow_in_kg_per_second: Sizable[float] = sized_field(rule=1.0 * Size.WATER_MASS_FLOW_RATE_IN_KG_PER_SECOND)


@pytest.mark.base
def test_a_sweep_that_only_contributes_counts_as_progress() -> None:
    """Catches the sweeps ending, or a contribution being lost or repeated, when a sweep resolves no configuration.

    The boiler's power is known only after the distribution's turn in the first sweep. The second sweep therefore
    brings nothing but the distribution's mass flow, and the pump, given first, needs a third.
    """
    engine = SizingFactEngine()
    pump, _, _ = engine.resolve_all([
        _PumpConfig(component_id=ComponentID(name="Pump")),
        _DistributionConfig(component_id=ComponentID(name="Distribution")),
        _BoilerConfig(component_id=ComponentID(name="Boiler")),
    ])
    assert pump.flow_in_kg_per_second == 0.5
    assert [
        (sweep.resolved, [(entry.producer, entry.fact, entry.value) for entry in sweep.contributed]) for sweep in engine.report.sweeps
    ] == [
        (("Distribution", "Boiler"), [("Boiler", "maximal_thermal_power_in_watt", 10_000.0)]),
        ((), [("Distribution", "water_mass_flow_rate_in_kg_per_second", 0.5)]),
        (("Pump",), []),
    ]


@pytest.mark.base
def test_a_cycle_of_contributions_alone_is_refused_naming_both_members() -> None:
    """Catches two configurations whose contributions read each other's fact being returned as if sizing had finished.

    Neither has a field left to size, so only the contributions that never get computed show the cycle.
    """
    with pytest.raises(ConfigSizingError) as refusal:
        SizingFactEngine().resolve_all([
            _DistributionConfig(component_id=ComponentID(name="Distribution")),
            _FlowBoilerConfig(component_id=ComponentID(name="Boiler")),
        ])
    message = str(refusal.value)
    assert "'Distribution' waits for ['maximal_thermal_power_in_watt']" in message
    assert "'Boiler' waits for ['water_mass_flow_rate_in_kg_per_second']" in message

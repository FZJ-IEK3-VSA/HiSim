"""Unit tests for the 3-state ``_NodePhase`` lifecycle in :mod:`hisim.config.engine`.

Covers the linear state machine ``PENDING -> RESOLVED -> CONTRIBUTED`` on ``_Node``:
enum cardinality, initial phase after registration, valid and rejected transitions,
phase guards in ``SizingFactEngine._fold_contributions``, and multi-sweep fixed-point
progression including nodes that stay ``RESOLVED`` across sweeps while their
contribution inputs are still pending.
"""

# pylint: disable=protected-access  # unit tests directly exercise the private _NodePhase/_Node lifecycle

from dataclasses import dataclass
from typing import Any, Dict, List

import pytest
from dataclasses_json import dataclass_json

from hisim.config import (
    ComponentID,
    ConfigBase,
    ConfigSizingError,
    FactContribution,
    Sizable,
    Size,
    SizingContext,
    SizingError,
    SizingFactEngine,
    sized_field,
)
from hisim.config.engine import _Node, _NodePhase


@dataclass_json
@dataclass
class _FirstProducerConfig(ConfigBase):
    """Fixture producer with no sizing inputs that emits ``heating_load_in_watt``."""

    component_id: ComponentID
    nominal_power_in_watt: float = 8_000.0

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine_node_phase._FirstProducerConfig"


_FirstProducerConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("heating_load_in_watt",),
        compute=lambda config, ctx: {"heating_load_in_watt": config.nominal_power_in_watt},
    ),
)


@dataclass_json
@dataclass
class _MidProducerConfig(ConfigBase):
    """Fixture producer sized from ``heating_load_in_watt`` that emits ``maximal_thermal_power_in_watt``."""

    component_id: ComponentID
    power_in_watt: Sizable[float] = sized_field(rule=1.25 * Size.HEATING_LOAD_IN_WATT)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine_node_phase._MidProducerConfig"


_MidProducerConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("maximal_thermal_power_in_watt",),
        compute=lambda config, ctx: {"maximal_thermal_power_in_watt": config.power_in_watt},
    ),
)


@dataclass_json
@dataclass
class _DeferredContributionConfig(ConfigBase):
    """Fixture with no sized fields whose contribution reads ``maximal_thermal_power_in_watt``.

    Because it has no ``needed_facts``, it resolves immediately on sweep 1 and waits in
    ``_NodePhase.RESOLVED`` until ``maximal_thermal_power_in_watt`` enters the pool.
    """

    component_id: ComponentID

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine_node_phase._DeferredContributionConfig"


def _compute_flow_from_power(config: Any, ctx: SizingContext) -> Dict[str, float]:
    """Compute a nominal water mass flow in kg/s from the maximal thermal power fact."""
    del config
    power = ctx.maximal_thermal_power_in_watt
    assert isinstance(power, (int, float))
    return {"water_mass_flow_rate_in_kg_per_second": float(power) / 20_000.0}


_DeferredContributionConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("water_mass_flow_rate_in_kg_per_second",),
        reads=("maximal_thermal_power_in_watt",),
        compute=_compute_flow_from_power,
    ),
)


@dataclass_json
@dataclass
class _FinalConsumerConfig(ConfigBase):
    """Fixture consumer sized from ``water_mass_flow_rate_in_kg_per_second``."""

    component_id: ComponentID
    design_flow_in_kg_per_second: Sizable[float] = sized_field(
        rule=1.0 * Size.WATER_MASS_FLOW_RATE_IN_KG_PER_SECOND
    )

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine_node_phase._FinalConsumerConfig"


@dataclass_json
@dataclass
class _CycleAlphaConfig(ConfigBase):
    """Fixture producer/consumer waiting on ``minimal_thermal_power_in_watt`` and emitting maximal power."""

    component_id: ComponentID
    power_in_watt: Sizable[float] = sized_field(rule=2.0 * Size.MINIMAL_THERMAL_POWER_IN_WATT)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine_node_phase._CycleAlphaConfig"


_CycleAlphaConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("maximal_thermal_power_in_watt",),
        compute=lambda config, ctx: {"maximal_thermal_power_in_watt": config.power_in_watt},
    ),
)


@dataclass_json
@dataclass
class _CycleBetaConfig(ConfigBase):
    """Fixture producer/consumer waiting on ``maximal_thermal_power_in_watt`` and emitting minimal power."""

    component_id: ComponentID
    power_in_watt: Sizable[float] = sized_field(rule=0.5 * Size.MAXIMAL_THERMAL_POWER_IN_WATT)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine_node_phase._CycleBetaConfig"


_CycleBetaConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("minimal_thermal_power_in_watt",),
        compute=lambda config, ctx: {"minimal_thermal_power_in_watt": config.power_in_watt},
    ),
)


def _phase(node: _Node) -> _NodePhase:
    """Return ``node.phase`` without mypy pinning the attribute's narrowed literal across mutations."""
    return node.phase


def _node_in_phase(phase: _NodePhase) -> _Node:
    """Return a registered ``_Node`` advanced via valid transitions to ``phase``."""
    initial = _FirstProducerConfig(component_id=ComponentID(name="Producer"), nominal_power_in_watt=8_000.0)
    resolved = _FirstProducerConfig(component_id=ComponentID(name="Producer"), nominal_power_in_watt=9_000.0)
    node = SizingFactEngine().register([initial])[0]
    if phase in (_NodePhase.RESOLVED, _NodePhase.CONTRIBUTED):
        node.mark_resolved(resolved)
    if phase is _NodePhase.CONTRIBUTED:
        node.mark_contributed()
    return node


@pytest.mark.base
def test_node_phase_enum_has_exactly_three_lifecycle_states() -> None:
    """Catches re-introducing a fourth state or changing the linear phase vocabulary."""
    assert list(_NodePhase) == [
        _NodePhase.PENDING,
        _NodePhase.RESOLVED,
        _NodePhase.CONTRIBUTED,
    ]


@pytest.mark.base
def test_registered_node_starts_pending_without_legacy_boolean_flags() -> None:
    """Catches nodes registering in the wrong phase or keeping coupled boolean fields alongside ``phase``."""
    nodes = SizingFactEngine().register([_FirstProducerConfig(component_id=ComponentID(name="Boiler"))])
    assert len(nodes) == 1
    node = nodes[0]
    assert node.phase is _NodePhase.PENDING
    assert not hasattr(node, "resolved")
    assert not hasattr(node, "contributed")


@pytest.mark.base
def test_node_linear_transitions_pending_to_resolved_to_contributed() -> None:
    """Catches ``mark_resolved`` or ``mark_contributed`` failing to update phase or stored resolved config."""
    initial = _FirstProducerConfig(component_id=ComponentID(name="Boiler"), nominal_power_in_watt=8_000.0)
    resolved = _FirstProducerConfig(component_id=ComponentID(name="Boiler"), nominal_power_in_watt=10_000.0)
    node = SizingFactEngine().register([initial])[0]
    assert _phase(node) is _NodePhase.PENDING
    assert node.config is initial

    node.mark_resolved(resolved)
    assert _phase(node) is _NodePhase.RESOLVED
    assert node.config is resolved

    node.mark_contributed()
    assert _phase(node) is _NodePhase.CONTRIBUTED
    assert node.config is resolved


@pytest.mark.base
@pytest.mark.parametrize(
    ("initial_phase", "action"),
    [
        (_NodePhase.PENDING, "contribute"),
        (_NodePhase.RESOLVED, "resolve"),
        (_NodePhase.CONTRIBUTED, "resolve"),
        (_NodePhase.CONTRIBUTED, "contribute"),
    ],
)
def test_node_rejects_every_out_of_order_transition(initial_phase: _NodePhase, action: str) -> None:
    """Catches any illegal phase transition (including skipping resolution or repeating a phase) succeeding silently."""
    node = _node_in_phase(initial_phase)
    original_config = node.config
    replacement = _FirstProducerConfig(component_id=ComponentID(name="Producer"), nominal_power_in_watt=12_000.0)

    with pytest.raises(SizingError, match=initial_phase.value):
        if action == "resolve":
            node.mark_resolved(replacement)
        else:
            node.mark_contributed()

    assert node.phase is initial_phase
    assert node.config is original_config


@pytest.mark.base
def test_fold_contributions_refuses_pending_and_already_contributed_nodes() -> None:
    """Catches ``_fold_contributions`` running compute or mutating the pool outside ``_NodePhase.RESOLVED``."""
    calls: List[str] = []

    @dataclass_json
    @dataclass
    class _CountingProducerConfig(ConfigBase):
        """Fixture recording every invocation of its contribution callback."""

        component_id: ComponentID

        @classmethod
        def get_main_classname(cls) -> str:
            """Returns a dummy classname, as the ConfigBase contract requires."""
            return "tests.test_sizing_engine_node_phase._CountingProducerConfig"

    def _count_compute(config: Any, ctx: SizingContext) -> Dict[str, float]:
        del ctx
        calls.append(config.component_id.name)
        return {"heating_load_in_watt": 5_000.0}

    _CountingProducerConfig.SIZING_CONTRIBUTIONS = (
        FactContribution(facts=("heating_load_in_watt",), compute=_count_compute),
    )

    engine = SizingFactEngine()
    node = engine.register([_CountingProducerConfig(component_id=ComponentID(name="Counter"))])[0]

    # PENDING -> refused without computing or polluting the pool.
    with pytest.raises(SizingError, match="pending"):
        engine._fold_contributions(node)
    assert _phase(node) is _NodePhase.PENDING
    assert not calls
    assert "Counter" not in engine._pool

    # RESOLVED -> folds once and advances to CONTRIBUTED.
    node.mark_resolved(node.config)
    records = engine._fold_contributions(node)
    assert records is not None
    assert len(records) == 1
    assert _phase(node) is _NodePhase.CONTRIBUTED
    assert calls == ["Counter"]
    assert engine._pool["Counter"]["heating_load_in_watt"] == 5_000.0

    # CONTRIBUTED -> refused without recomputing.
    with pytest.raises(SizingError, match="contributed"):
        engine._fold_contributions(node)
    assert _phase(node) is _NodePhase.CONTRIBUTED
    assert calls == ["Counter"]


@pytest.mark.base
def test_fold_contributions_keeps_node_resolved_while_contribution_reads_are_pending() -> None:
    """Catches a resolved node with pending contribution reads prematurely transitioning to ``CONTRIBUTED``."""
    engine = SizingFactEngine()
    nodes = engine.register(
        [
            _DeferredContributionConfig(component_id=ComponentID(name="Deferred")),
            _MidProducerConfig(component_id=ComponentID(name="Mid")),
            _FirstProducerConfig(component_id=ComponentID(name="First"), nominal_power_in_watt=8_000.0),
        ]
    )
    deferred_node = nodes[0]
    mid_node = nodes[1]
    first_node = nodes[2]
    deferred_node.mark_resolved(deferred_node.config)

    # Mid has not contributed maximal_thermal_power_in_watt yet -> stays RESOLVED.
    assert engine._fold_contributions(deferred_node) is None
    assert _phase(deferred_node) is _NodePhase.RESOLVED
    assert "Deferred" not in engine._pool

    # Once Mid folds its contribution into the pool, Deferred folds and reaches CONTRIBUTED.
    first_node.mark_resolved(first_node.config)
    assert engine._fold_contributions(first_node) is not None
    mid_node.mark_resolved(
        _MidProducerConfig(component_id=ComponentID(name="Mid"), power_in_watt=10_000.0)
    )
    assert engine._fold_contributions(mid_node) is not None

    records = engine._fold_contributions(deferred_node)
    assert records is not None
    assert _phase(deferred_node) is _NodePhase.CONTRIBUTED
    assert engine._pool["Deferred"]["water_mass_flow_rate_in_kg_per_second"] == pytest.approx(0.5)


@pytest.mark.base
def test_resolve_all_drives_deferred_node_across_pending_resolved_and_contributed_sweeps() -> None:
    """Catches multi-sweep ``resolve_all`` losing track of a node waiting in ``RESOLVED`` across sweeps.

    With input order ``[Deferred, Mid, First, Final]``:
    - Sweep 1 resolves ``Deferred`` (stays ``RESOLVED``, waiting on ``Mid``) and resolves+contributes ``First``.
    - Sweep 2 retries ``Deferred`` (still ``RESOLVED``), resolves+contributes ``Mid``, and skips ``First`` (``CONTRIBUTED``).
    - Sweep 3 folds ``Deferred`` (``RESOLVED -> CONTRIBUTED``) and resolves+contributes ``Final``.
    """
    engine = SizingFactEngine()
    resolved = engine.resolve_all(
        [
            _DeferredContributionConfig(component_id=ComponentID(name="Deferred")),
            _MidProducerConfig(component_id=ComponentID(name="Mid")),
            _FirstProducerConfig(component_id=ComponentID(name="First"), nominal_power_in_watt=8_000.0),
            _FinalConsumerConfig(component_id=ComponentID(name="Final")),
        ]
    )

    assert engine.resolution_order == ["Deferred", "First", "Mid", "Final"]
    assert resolved[1].power_in_watt == pytest.approx(10_000.0)
    assert resolved[3].design_flow_in_kg_per_second == pytest.approx(0.5)

    sweeps = engine.report.sweeps
    assert len(sweeps) == 3
    assert sweeps[0].resolved == ("Deferred", "First")
    assert [entry.producer for entry in sweeps[0].contributed] == ["First"]
    assert sweeps[1].resolved == ("Mid",)
    assert [entry.producer for entry in sweeps[1].contributed] == ["Mid"]
    assert sweeps[2].resolved == ("Final",)
    assert [entry.producer for entry in sweeps[2].contributed] == ["Deferred"]


@pytest.mark.base
def test_resolve_all_reports_deadlocked_pending_nodes() -> None:
    """Catches the stuck-node filter missing nodes that remain in ``_NodePhase.PENDING`` after a cycle."""
    engine = SizingFactEngine()
    with pytest.raises(ConfigSizingError, match="sizing made no further progress") as refusal:
        engine.resolve_all(
            [
                _CycleAlphaConfig(component_id=ComponentID(name="Alpha")),
                _CycleBetaConfig(component_id=ComponentID(name="Beta")),
            ]
        )
    message = str(refusal.value)
    assert "Alpha" in message
    assert "Beta" in message

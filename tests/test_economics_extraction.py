"""Unit tests for the simulation-extraction side of seam 1 (roadmap/cost-spec-v2.md §2.1, W1.5).

Everything here runs against hand-built component stubs and an in-memory results frame — the
same objects the postprocessing bridge sees, without any simulator machinery. The concern is
purely "are the right physical quantities extracted", never "are they priced correctly".

**Surface.** `bridge.build_evaluation_inputs` and `adapter.py`: the layer that reads a finished
run's component objects, configs and result columns and produces `EvaluationInputs`. W1.5 called
this out as the inverted risk of the module — extraction was the *least*-tested layer, covered
only transitively by the one `extendedbase` simulation test — and this file is the answer to it.

**How it covers it.** Fixture-based, with fakes rather than real components: `FakeHeatPump`,
`ElectricityMeter` and `FuelMeter` implement exactly the attributes the bridge reads, so a test
failure points at the bridge instead of at a component's unrelated refactor. Expected values are
hand-derived from the stub inputs (24 x 1000 Wh -> 24 kWh; 20 kWh at 10 kWh/l -> 2 l; a 1..48 kW
ramp -> monthly maxima 4, 8, ... 48 kW), never read from a golden file, and no cost database is
consulted except in the one faithfulness test that deliberately needs a missing device entry.

**Error class.** A failure here means "wrong physical quantities in" (cost-spec-v2 §2.1) —
energy summed over the wrong column, a unit conversion lost, a peak window mis-derived, a subject
silently dropped. Pricing bugs live one seam downstream and cannot fail these tests; conversely,
if this file is green, an implausible cost result is a data or formula problem, not an extraction
problem. `TestFaithfulness` additionally pins the W1.1/D7 policy that `economic_inputs.json` is a
*pure* extract: written first and unconditionally, with the resolvability check strictly
downstream of it and hard-failing rather than dropping subjects.

Two classes pin the D25 tightening of that policy. `TestUnresolvedSubjects` covers the two ways a
component the adapter *recognizes* could previously vanish from the cost model without a trace —
a registered extractor returning nothing (issue #2) and a meter whose configured fuel maps to no
carrier, which used to be billed as heating oil (issue #3) — and `TestEnergyFlowHookAdoption`
pins the meter-path precedence of issue #18: the component's own `get_energy_flow_facts` first,
the adapter's class-name table second, with the capacity peaks still coming from the table because
the hook cannot express them. Quantities are kWh on both paths (D26).

The third way a component could vanish is now closed here too, and it is why every stub in this
file declares a `cost_relevance`. An *undeclared* component used to be dropped from the extract
and logged at INFO level; it becomes an `UnresolvedSubject` and fails the evaluation instead
(§9.2), so a stub that merely borrowed a real class's name would no longer reach the path it is
meant to exercise. `FakeController` keeps its missing declaration deliberately — it is the defect
under test — and `FakeFreeOfCostController` is the control that shows the declared "costs
nothing" answer still costs nothing.
"""

import ast
import datetime
import importlib
import json
import os
from typing import Any, ClassVar, Dict, List, Set, Tuple, Type

import pandas as pd
import pytest

from hisim import loadtypes as lt
from hisim.component import Component, ComponentKind
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts, CostRelevance, EnergyFlowFacts
from hisim.contracts.energy_ports import MeteredExchange
from hisim.contracts.port_energies import PortEnergies
from hisim.economics import adapter
from hisim.economics.bridge import MeterExchangeBilling, _peaks_from_power_series, _sum_output_column, build_evaluation_inputs
from hisim.economics.carriers import EnergyCarrier
from hisim.loadtypes import ComponentType, Units
from tests.fake_component_source import NamedComponentSource

pytestmark = pytest.mark.base


def _build_inputs(components: Any, outputs: Any, results: Any, sim_params: Any) -> Any:
    """Call `build_evaluation_inputs` with an empty `PortEnergies` for extraction tests."""
    return build_evaluation_inputs(components, outputs, results, sim_params, port_energies=PortEnergies())


class _Output:
    """Stand-in for hisim.component.ComponentOutput (only these three fields are read).

    The bridge locates a meter's series by finding the position of `(component_name, field_name)`
    in the list of all outputs and taking the results frame column at that index, so a fake needs
    nothing more than those two strings. Using a stub instead of the real class keeps the tests
    independent of whatever else `ComponentOutput` grows.

    `unit` defaults to `WATT_HOUR`, the unit every billable meter column is declared in, because
    both summing paths convert by the declared unit rather than assuming one: the meters' own
    `get_energy_flow_facts` hooks filter on it so a same-named power output in watts can never be
    summed as energy, and `bridge._sum_output_column` reads it through `EnergyUnitConversion`. A
    power column has to say so explicitly.
    """

    def __init__(
        self,
        component_name: str,
        field_name: str,
        unit: Any = lt.Units.WATT_HOUR,
        load_type: Any = None,
    ) -> None:
        self.component_name = component_name
        self.field_name = field_name
        self.unit = unit
        self.load_type = load_type


class _Wrapper:
    """Stand-in for ComponentWrapper: the bridge only reaches for `.my_component`.

    Postprocessing hands the bridge the simulator's list of wrapped components, and the bridge
    unwraps each one before asking it anything. Faking the wrapper rather than importing it keeps
    this file free of simulator imports, which is the point of testing extraction in isolation.
    """

    def __init__(self, component) -> None:
        self.my_component = component


class _Config:
    """A component config: an attribute bag, exactly what the adapter expects.

    The compatibility adapter (§10.0 rule 4) reads named attributes off a component's config —
    `fuel_loadtype`, a heating value, a capacity — without knowing the config's class, so an
    ad-hoc namespace is a faithful stand-in. Components that have adopted `get_cost_facts()`
    ignore this entirely and read their own dataclass instead.
    """

    def __init__(self, **attributes) -> None:
        """Takes any keyword as an attribute; `fuel_loadtype` is declared because tests set it."""
        # `getattr(config, "fuel_loadtype", None)` is what the adapter does, so declaring the
        # attribute as None changes nothing for it and gives the tests something to assign to.
        self.fuel_loadtype: Any = attributes.pop("fuel_loadtype", None)
        self.__dict__.update(attributes)


class FakeHeatPump(NamedComponentSource):
    """A component that adopted the new API (`get_cost_facts`, §9.1).

    Represents the target state: the class declares `cost_relevance = PRICED` and returns its own
    facts, so the bridge uses them verbatim and the adapter is never consulted. The asset class is
    a constructor argument so the same stub can play both a priceable subject and — as
    `WINDTURBINE`, which no shipped device file covers — an unresolvable one.
    """

    cost_relevance = CostRelevance.PRICED

    def __init__(
        self,
        component_name: str = "FakeHeatPump",
        asset_class=ComponentType.HEAT_PUMP,
        size: float = 9.0,
    ) -> None:
        """A priced component of the given asset class and size."""
        self.component_name = component_name
        self.config = _Config()
        self._asset_class = asset_class
        self._size = size

    def get_cost_facts(self) -> ComponentCostFacts:
        """9 kW of whatever asset class the test asked for, or whatever size the test set.

        The size is a constructor argument so the same stub can also play a device the setup
        built and then sized away (0 kW) and one whose declaration is simply wrong (a negative
        size), which are the two halves of the not-installed rule.
        """
        return ComponentCostFacts(
            asset_class=self._asset_class, size=self._size, size_unit=Units.KILOWATT
        )


class FakeController(NamedComponentSource):
    """A component with no cost declaration at all (must abort the run, never be priced).

    §9.2 makes the declaration mandatory, so this stub is a *defect*, not a controller: it has no
    `cost_relevance` and no adapter entry, which is the combination that makes the bridge produce
    an unresolved subject and the D7 check refuse to price anything. A real controller with no
    cost of its own declares `FREE_OF_COST` and is skipped silently; that is a different stub and
    a different outcome, which is exactly what §9.2 exists to keep apart.
    """

    def __init__(self) -> None:
        """A component with no cost declaration of any kind."""
        self.component_name = "FakeController"
        self.config = _Config()


class FakeFreeOfCostController(NamedComponentSource):
    """A controller that declares `FREE_OF_COST` — the legitimate "costs nothing" answer.

    The counterpart to `FakeController`, and the reason the abort above is not simply "controllers
    break the cost model": a component that has stated it has no cost of its own contributes
    neither facts nor a blocker, and the bridge drops it without a word.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    def __init__(self) -> None:
        """A declared cost-free component."""
        self.component_name = "FakeFreeOfCostController"
        self.config = _Config()


class ElectricityMeter(NamedComponentSource):
    """Electricity meter stand-in declaring its grid exchange in W, as the real meter does.

    Declares `METER` and `metered_exchanges()` naming `ElectricityFromGridInWatt` / `ElectricityToGridInWatt`
    (in W), which `bridge._billing_determinants` integrates into kWh and reads for 15-minute capacity peaks.
    Carries the class name `ElectricityMeter` so `FactsExtractors` also prices the meter hardware.
    """

    cost_relevance = CostRelevance.METER

    ElectricityFromGridInWatt = "ElectricityFromGridInWatt"
    ElectricityToGridInWatt = "ElectricityToGridInWatt"

    def __init__(self) -> None:
        """A meter declaring its electricity exchange, with no custom flow hook."""
        self.component_name = "ElectricityMeter"
        self.config = _Config()
        self.get_energy_flow_facts: Any = None

    def metered_exchanges(self) -> Tuple[MeteredExchange, ...]:
        """Declare the grid import and export power outputs."""
        return (
            MeteredExchange(
                lt.EnergyBalanceCarrier.ELECTRICITY,
                self.ElectricityFromGridInWatt,
                self.ElectricityToGridInWatt,
            ),
        )


class FuelMeter(NamedComponentSource):
    """Fuel meter stand-in declaring its boundary exchange for any supplied fuel (oil, pellets, wood chips, district heat)."""

    cost_relevance = CostRelevance.METER

    HeatConsumption = "HeatConsumption"

    def __init__(
        self,
        carrier: lt.EnergyBalanceCarrier = lt.EnergyBalanceCarrier.HEATING_OIL,
        component_name: str = "FuelMeter",
    ) -> None:
        """A fuel meter declaring one import exchange for `carrier`."""
        self.component_name = component_name
        self.carrier = carrier
        self.config = _Config(
            fuel_loadtype=lt.LoadTypes.OIL, heating_value_of_fuel_in_kwh_per_liter=10.0
        )
        self.get_energy_flow_facts: Any = None

    def metered_exchanges(self) -> Tuple[MeteredExchange, ...]:
        """Declare the fuel consumption exchange."""
        return (MeteredExchange(self.carrier, self.HeatConsumption),)


class EmsAsMeter(NamedComponentSource):
    """Stand-in for a priced energy manager acting as a meter by declaring `metered_exchanges()`."""

    cost_relevance = CostRelevance.PRICED

    def __init__(self, component_name: str = "EmsMeter") -> None:
        """An EMS with cost facts and a declared electricity exchange."""
        self.component_name = component_name
        self.config = _Config()

    def get_cost_facts(self) -> ComponentCostFacts:
        """Return EMS device cost facts."""
        return ComponentCostFacts(
            asset_class=ComponentType.ENERGY_MANAGEMENT_SYSTEM, size=1.0, size_unit=Units.ANY
        )

    def metered_exchanges(self) -> Tuple[MeteredExchange, ...]:
        """Declare the grid exchange that the EMS meters directly."""
        return (
            MeteredExchange(
                lt.EnergyBalanceCarrier.ELECTRICITY,
                "EmsGridImportInWatt",
                "EmsGridExportInWatt",
            ),
        )


class HeatingMeterStub(NamedComponentSource):
    """Stand-in for legacy `HeatingMeter`: `cost_relevance = METER` with no declared `metered_exchanges()` (D7)."""

    cost_relevance = CostRelevance.METER

    def __init__(self, component_name: str = "HeatingMeter") -> None:
        """A meter declaring no exchange."""
        self.component_name = component_name
        self.config = _Config()

    def metered_exchanges(self) -> Tuple[MeteredExchange, ...]:
        """Legacy `HeatingMeter` declares no exchange."""
        return ()


class GenericBoiler(NamedComponentSource):
    """Class name matters: it is in `FactsExtractors.BY_CLASS_NAME`, keyed on exactly this name.

    The compatibility extractor picks the boiler's asset class from the fuel in its config, and
    returns None for a fuel that has no boiler asset class at all. That combination — a
    *registered* class yielding no facts — is what issue #2 was about, so the stub exists to
    produce it on demand: an OIL config resolves to the oil-boiler class, an ELECTRICITY one
    resolves to nothing.
    """

    cost_relevance = CostRelevance.PRICED

    def __init__(self, energy_carrier=lt.LoadTypes.OIL, component_name: str = "Boiler") -> None:
        """A boiler the compatibility table knows, burning the given carrier."""
        self.component_name = component_name
        self.config = _Config(energy_carrier=energy_carrier, maximal_thermal_power_in_watt=12000.0)


class _CountingFlowHook:
    """An adopted `get_energy_flow_facts` (§3.4), installed on a meter stub and counting calls.

    Attached to an instance rather than to a class on purpose: the adapter's meter table is keyed
    by class *name*, so a subclass would silently drop out of the compatibility path and the test
    could no longer tell which of the two paths produced a number. Installing the hook on an
    instance of the `ElectricityMeter` stub keeps the class exactly as the adapter knows it, and
    the declared flows are values the results frame does not contain — so whichever number comes
    out identifies the path that produced it.
    """

    def __init__(self, bought_in_kwh: float, sold_in_kwh: float = 0.0) -> None:
        self.bought_in_kwh = bought_in_kwh
        self.sold_in_kwh = sold_in_kwh
        self.calls = 0

    def __call__(self, all_outputs, postprocessing_results) -> EnergyFlowFacts:
        """The hook itself: records the call and returns the declared boundary flows."""
        self.calls += 1
        return EnergyFlowFacts(
            carrier=EnergyCarrier.ELECTRICITY,
            energy_bought_in_kwh=self.bought_in_kwh,
            energy_sold_in_kwh=self.sold_in_kwh,
        )


class FakeZeroSizedMeteredDevice(NamedComponentSource):
    """A device configured at zero size that nevertheless reports boundary energy flows.

    The counter-example to `adapter._resolved_or_not_installed`'s claim that a zero-size device
    moves no energy. It is a `PRICED` component with an adopted `get_cost_facts()` returning a
    0 kWp PV system — so the extraction comes back as "not installed" — and an adopted
    `get_energy_flow_facts()` hook whose kWh the test dials, so the same component can play both
    halves of the rule: the ordinary zero-size device that also metered zero, and the contradiction
    that must stop the run.
    """

    cost_relevance = CostRelevance.PRICED

    def __init__(self, bought_in_kwh: float = 0.0, component_name: str = "ZeroSizedPv") -> None:
        """A 0 kWp PV system whose meter reports the given purchased energy."""
        self.component_name = component_name
        self.config = _Config()
        self.get_energy_flow_facts: Any = _CountingFlowHook(bought_in_kwh=bought_in_kwh)

    def get_cost_facts(self) -> ComponentCostFacts:
        """0 kWp: the size that makes the adapter report the component as not installed."""
        return ComponentCostFacts(asset_class=ComponentType.PV, size=0.0, size_unit=Units.KILOWATT)


class _SimulationParameters:
    """The handful of attributes `build_evaluation_inputs` reads off SimulationParameters.

    Year, timestep length, the date range and the result directory are the whole dependency —
    which is itself worth pinning, because anything more would mean the extraction layer had
    started to depend on simulator state it cannot serialize into `economic_inputs.json`. The
    `days` argument is what drives the simulated-period fraction the engine annualizes with.
    """

    def __init__(self, days: int = 1, seconds_per_timestep: int = 900, year: int = 2024) -> None:
        self.year = year
        self.seconds_per_timestep = seconds_per_timestep
        self.start_date = datetime.datetime(year, 1, 1)
        self.end_date = self.start_date + datetime.timedelta(days=days)
        self.result_directory = ""


def _fail_evaluation(inputs) -> str:
    """Runs the D7 resolution check over extracted inputs and returns the raised error's message.

    Shared by every test that has to show a subject *blocking* rather than merely being recorded:
    extraction only writes `unresolved_subjects` into the record, and it is this check — the one
    `bridge.compute_lifecycle_costs` calls — that turns them into the refusal to produce partial
    cost results. Asserting on its message is what distinguishes the D7 abort from a warning.

    Args:
        inputs: The `EvaluationInputs` an extraction produced.

    Returns:
        The `UnresolvableSubjectsError` message; the call fails the test if nothing is raised.
    """
    from hisim.economics.database import CostDatabase
    from hisim.economics.evaluator import EconomicEvaluator, UnresolvableSubjectsError, require_resolvable_subjects
    from hisim.economics.parameters import EconomicParameters

    evaluator = EconomicEvaluator(
        CostDatabase(), EconomicParameters(country="DE", price_basis_year=2024)
    )
    with pytest.raises(UnresolvableSubjectsError) as raised:
        require_resolvable_subjects(inputs, evaluator)
    return str(raised.value)


def _results_frame(columns) -> pd.DataFrame:
    """Column order defines the index the bridge uses to find an output's series.

    Takes `(name, values)` pairs and builds the in-memory results frame postprocessing holds
    after a run. The names are irrelevant to the bridge — it locates a series *positionally*, by
    the index of the matching entry in the list of all outputs — so a test must keep this frame's
    column order aligned with the `_Output` list it passes alongside.
    """
    return pd.DataFrame(dict(columns))


class TestFactsExtraction:
    """Which subjects come out of a set of wrapped components."""

    def test_component_with_get_cost_facts_becomes_a_subject(self):
        """The adopted API is used verbatim, keyed by the component name."""
        component = FakeHeatPump()
        inputs = _build_inputs([_Wrapper(component)], [], pd.DataFrame(), _SimulationParameters())
        assert [subject_facts.subject for subject_facts in inputs.cost_facts] == ["FakeHeatPump"]
        facts = inputs.cost_facts[0].facts
        assert facts.asset_class is ComponentType.HEAT_PUMP
        assert facts.size == pytest.approx(9.0)
        assert facts.size_unit is Units.KILOWATT

    def test_undeclared_component_becomes_an_unresolved_subject(self):
        """A component with no declaration aborts the evaluation instead of being skipped (§9.2).

        Inverted from ``test_undeclared_component_is_skipped``, which pinned the parallel-phase
        leniency: an undeclared component used to be dropped from the extract and mentioned at
        INFO level, so a forgotten declaration cost a device its place in every cost result and
        said so only in a log nobody reads. The declaration is mandatory now, so the component
        becomes an `UnresolvedSubject` and the downstream D7 check turns it into a hard failure.
        """
        inputs = _build_inputs([_Wrapper(FakeController())], [], pd.DataFrame(), _SimulationParameters())
        assert inputs.cost_facts == []
        assert inputs.billing == []
        assert [item.subject for item in inputs.unresolved_subjects] == ["FakeController"]
        reason = inputs.unresolved_subjects[0].reason
        assert "FakeController" in reason  # the class, so the reader knows which file to open
        assert "cost_relevance" in reason  # what is missing ...
        assert "FREE_OF_COST" in reason  # ... and what may be written instead
        message = _fail_evaluation(inputs)
        assert "FakeController" in message
        assert "no partial cost results" in message  # the D7 refusal, not a warning

    def test_a_component_declared_free_of_cost_is_skipped_silently(self):
        """The declared "costs nothing" answer stays free: no facts, no billing, no blocker.

        The control for the test above — without it, the abort could just as well be "any
        component the cost model has no facts for", which would make `FREE_OF_COST` unusable and
        break every controller in the fleet.
        """
        inputs = _build_inputs([_Wrapper(FakeFreeOfCostController())], [], pd.DataFrame(), _SimulationParameters())
        assert inputs.cost_facts == []
        assert inputs.billing == []
        assert inputs.unresolved_subjects == []

    def test_zero_size_component_is_skipped_instead_of_killing_the_evaluation(self):
        """A device the setup built and then sized to zero is "not installed", not invalid data.

        `share_of_maximum_pv_potential = 0` still constructs a PV system, at 0 kWp; the whole
        lifecycle evaluation used to die on its facts' validation. It must now be excluded from
        pricing, and it must not become an unresolved subject either, because that aborts the
        evaluation just as thoroughly under D7.
        """
        component = FakeHeatPump(component_name="ZeroSizedPv", size=0.0)
        inputs = _build_inputs([_Wrapper(component)], [], pd.DataFrame(), _SimulationParameters())
        assert inputs.cost_facts == []
        assert inputs.unresolved_subjects == []

    def test_a_not_installed_component_that_metered_nothing_is_still_billed_its_zeros(self):
        """The rule as it stands: zero size, zero flows — skipped from pricing, determinants kept.

        The determinants of a device that measured nothing are themselves zero, so keeping them
        changes no bill; what they do is keep the carrier on the boundary, which is why the bridge
        appends them rather than dropping the component wholesale. This is the control for the test
        below: without it, the refusal there could just as well be "a not-installed component may
        not meter at all".
        """
        inputs = _build_inputs(
            [_Wrapper(FakeZeroSizedMeteredDevice(bought_in_kwh=0.0))], [], pd.DataFrame(), _SimulationParameters()
        )
        assert inputs.cost_facts == []
        assert inputs.unresolved_subjects == []
        assert [determinants.energy_bought_in_kwh for determinants in inputs.billing] == [0.0]

    def test_a_not_installed_component_that_metered_energy_aborts_instead_of_being_billed(self):
        """The adapter's assumption is checked, not trusted: flows from a zero-size device stop the run.

        `adapter._resolved_or_not_installed` excludes a zero-size component from pricing on the
        grounds that such a device moves no energy. Where that is false the two available answers
        are both wrong — billing the flows charges energy to a device the result says is absent,
        dropping them silently loses measured energy off the boundary — so the component becomes an
        unresolved subject and the D7 check refuses to price the rest of the fleet around it. The
        reason has to name the non-zero figure, because "zero size but metered" is a defect in the
        setup and the reader has to know which of the two statements to believe.
        """
        inputs = _build_inputs(
            [_Wrapper(FakeZeroSizedMeteredDevice(bought_in_kwh=1234.0))], [], pd.DataFrame(), _SimulationParameters()
        )
        assert inputs.cost_facts == []
        assert inputs.billing == []  # not billed, which is the whole point
        assert [item.subject for item in inputs.unresolved_subjects] == ["ZeroSizedPv"]
        reason = inputs.unresolved_subjects[0].reason
        assert "zero size" in reason
        assert "energy_bought_in_kwh" in reason  # the field that contradicts it, by name
        message = _fail_evaluation(inputs)
        assert "ZeroSizedPv" in message
        assert "no partial cost results" in message

    def test_zero_size_extraction_carries_a_reason(self):
        """The skip is stated, not silent: the adapter names the class and why it contributes nothing."""
        extraction = adapter.extract_cost_facts(FakeHeatPump(size=0.0))
        assert extraction.facts is None
        assert extraction.unresolved_reason is None
        assert "zero size" in (extraction.not_installed_reason or "")
        assert "not installed" in (extraction.not_installed_reason or "")

    def test_negative_size_still_fails_fast(self):
        """The other direction: zero is a statement, a negative size is corrupt and must raise."""
        with pytest.raises(ValueError, match="size"):
            adapter.extract_cost_facts(FakeHeatPump(size=-3.0))

    def test_simulated_period_fraction_follows_the_date_range(self):
        """One simulated day of a 365-day year -> 1/365; a full year -> 1.0."""
        one_day = _build_inputs([], [], pd.DataFrame(), _SimulationParameters(days=1))
        assert one_day.simulated_period_fraction == pytest.approx(1.0 / 365.0)
        assert one_day.simulation_year == 2024
        full_year = _build_inputs([], [], pd.DataFrame(), _SimulationParameters(days=365))
        assert full_year.simulated_period_fraction == pytest.approx(1.0)
        # Longer runs are clamped to the first simulated year (roadmap/cost_module_issues.md #15).
        two_years = _build_inputs([], [], pd.DataFrame(), _SimulationParameters(days=730))
        assert two_years.simulated_period_fraction == pytest.approx(1.0)


class TestFactsExtractionRecordRefusesTwoAnswers:
    """The three-field union may state at most one thing, and says so at construction."""

    def test_two_fields_at_once_are_refused(self):
        """Facts beside a reason would be read as resolved and the reason would vanish.

        `bridge.py` reads the record by branch order — facts first, then `unresolved_reason`, then
        `not_installed_reason` — so a record carrying two of them is not an ambiguity the caller
        can notice: it silently drops the later one. That is the class of silent omission the
        record exists to close, so the contradiction fails where it is built.
        """
        facts = ComponentCostFacts(
            asset_class=ComponentType.HEAT_PUMP, size=9.0, size_unit=Units.KILOWATT
        )
        with pytest.raises(ValueError, match="at once"):
            adapter.FactsExtraction(facts=facts, unresolved_reason="and also unpriceable")
        with pytest.raises(ValueError, match="at once"):
            adapter.FactsExtraction(
                unresolved_reason="unpriceable", not_installed_reason="also absent"
            )

    def test_the_empty_record_is_a_legitimate_answer(self):
        """All-None is what `FREE_OF_COST` and an unknown, undeclared class both return."""
        empty = adapter.FactsExtraction()
        assert empty.facts is None
        assert empty.unresolved_reason is None
        assert empty.not_installed_reason is None


class TestMeterExtraction:
    """Meter outputs -> BillingDeterminants."""

    def test_sum_output_column_converts_wh_to_kwh(self):
        """The bridge sums the Wh column and scales by 1e-3; unknown outputs give None."""
        all_outputs = [_Output("Meter", "Other"), _Output("Meter", "ElectricityFromGrid")]
        results = _results_frame([("a", [1000.0, 2000.0, 0.0]), ("b", [500.0, 250.0, 250.0])])
        assert _sum_output_column(
            "Meter", "ElectricityFromGrid", all_outputs, results, 900
        ) == pytest.approx(1.0)
        assert _sum_output_column("Meter", "Missing", all_outputs, results, 900) is None

    def test_the_billing_sum_converts_by_the_declared_unit_like_the_balance_does(self):
        """One conversion table for both paths, so a bill and a chart cannot disagree (review).

        The billing sum used to hardcode `* 1e-3`, which is right for the Wh every shipped meter
        column is declared in and wrong for anything else. Here the same column is declared in kWh
        and in W, and the result follows the declaration rather than the old assumption.
        """
        results = _results_frame([("a", [1.5, 2.5])])
        in_kwh = [_Output("Meter", "Column", unit=lt.Units.KWH)]
        assert _sum_output_column("Meter", "Column", in_kwh, results, 900) == pytest.approx(4.0)
        in_watt = [_Output("Meter", "Column", unit=lt.Units.WATT)]
        # 4 W-steps of 900 s = 4 x 0.25 Wh = 1 Wh = 1e-3 kWh.
        assert _sum_output_column("Meter", "Column", in_watt, results, 900) == pytest.approx(1e-3)

    def test_a_meter_column_in_an_unconvertible_unit_is_refused(self):
        """A degree Celsius is not energy, and billing it would be a number out of nowhere."""
        results = _results_frame([("a", [1.0, 2.0])])
        outputs = [_Output("Meter", "Column", unit=lt.Units.CELSIUS)]
        with pytest.raises(CostDataError, match="neither an energy nor a power unit"):
            _sum_output_column("Meter", "Column", outputs, results, 900)

    def test_electricity_meter_yields_bought_sold_and_peaks(self):
        """Bought/sold energy in kWh and the 15-minute peaks come from the declared W exchange."""
        meter = ElectricityMeter()
        all_outputs = [
            _Output("ElectricityMeter", "ElectricityFromGridInWatt", unit=lt.Units.WATT),
            _Output("ElectricityMeter", "ElectricityToGridInWatt", unit=lt.Units.WATT),
        ]
        # 23 steps at 4000 W (1 kWh each) + 1 step at 8000 W (2 kWh) = 25 kWh bought, 8 kW peak.
        bought_w = [4000.0] * 23 + [8000.0]
        sold_w = [2000.0] * 24  # 0.5 kWh per 15-min step -> 12 kWh sold
        results = _results_frame([("bought_w", bought_w), ("sold_w", sold_w)])
        inputs = _build_inputs([_Wrapper(meter)], all_outputs, results, _SimulationParameters(seconds_per_timestep=900))
        assert len(inputs.billing) == 1
        determinants = inputs.billing[0]
        assert determinants.carrier is EnergyCarrier.ELECTRICITY
        assert determinants.energy_bought_in_kwh == pytest.approx(25.0)
        assert determinants.energy_sold_in_kwh == pytest.approx(12.0)
        assert determinants.annual_peak_in_kw == pytest.approx(8.0)
        # The meter hardware itself is a priced device as well.
        assert [subject_facts.subject for subject_facts in inputs.cost_facts] == ["ElectricityMeter"]
        assert inputs.cost_facts[0].facts.asset_class is ComponentType.ELECTRICITY_METER

    def test_fuel_meter_quantity_stays_in_kilowatt_hours(self):
        """`energy_bought_in_kwh` holds kWh for oil too — read from `metered_exchanges()` (D26)."""
        all_outputs = [_Output("FuelMeter", "HeatConsumption")]
        results = _results_frame([("heat", [1000.0] * 20)])  # 1 kWh per step -> 20 kWh
        inputs = _build_inputs([_Wrapper(FuelMeter())], all_outputs, results, _SimulationParameters())
        assert inputs.billing[0].carrier is EnergyCarrier.HEATING_OIL
        assert inputs.billing[0].energy_bought_in_kwh == pytest.approx(20.0)
        assert not hasattr(adapter, "_fuel_quantity")

    def test_district_heating_exchange_bills_district_heating_by_exchange_not_class_name(self):
        """Catches district-heating setups going unbilled or needing a class-name meter row."""
        meter = FuelMeter(carrier=lt.EnergyBalanceCarrier.DISTRICT_HEAT, component_name="DistrictMeter")
        all_outputs = [_Output("DistrictMeter", "HeatConsumption")]
        results = _results_frame([("heat", [2000.0] * 10)])  # 20 kWh
        inputs = _build_inputs([_Wrapper(meter)], all_outputs, results, _SimulationParameters())
        assert inputs.unresolved_subjects == []
        assert len(inputs.billing) == 1
        assert inputs.billing[0].carrier is EnergyCarrier.DISTRICT_HEATING
        assert inputs.billing[0].energy_bought_in_kwh == pytest.approx(20.0)

    def test_ems_acting_as_meter_is_billed_from_its_declared_exchange(self):
        """Catches a setup whose energy manager declares `metered_exchanges()` being ignored by billing."""
        ems = EmsAsMeter()
        all_outputs = [
            _Output("EmsMeter", "EmsGridImportInWatt", unit=lt.Units.WATT),
            _Output("EmsMeter", "EmsGridExportInWatt", unit=lt.Units.WATT),
        ]
        results = _results_frame([("imp", [4000.0] * 4), ("exp", [1000.0] * 4)])
        inputs = _build_inputs([_Wrapper(ems)], all_outputs, results, _SimulationParameters(seconds_per_timestep=900))
        assert inputs.unresolved_subjects == []
        assert len(inputs.billing) == 1
        assert inputs.billing[0].carrier is EnergyCarrier.ELECTRICITY
        assert inputs.billing[0].energy_bought_in_kwh == pytest.approx(4.0)
        assert inputs.billing[0].energy_sold_in_kwh == pytest.approx(1.0)
        assert inputs.billing[0].annual_peak_in_kw == pytest.approx(4.0)

    def test_heating_meter_with_no_exchange_produces_no_billing_row(self):
        """Catches legacy `HeatingMeter` still being billed by class name after D7 dropped its row."""
        all_outputs = [_Output("HeatingMeter", "HeatConsumption")]
        results = _results_frame([("heat", [1000.0] * 10)])
        inputs = _build_inputs([_Wrapper(HeatingMeterStub())], all_outputs, results, _SimulationParameters())
        assert inputs.billing == []
        assert inputs.unresolved_subjects == []

    def test_billing_carrier_override_on_metered_exchange_is_honored(self):
        """Catches `MeteredExchange.billing_carrier` (e.g. LPG on an LPG-tank gas meter) being ignored."""
        exchange = MeteredExchange(
            lt.EnergyBalanceCarrier.NATURAL_GAS,
            "GasFromGrid",
            "GasToGridInWattHour",
            billing_carrier=EnergyCarrier.LPG,
        )
        assert MeterExchangeBilling.billing_carrier_of(exchange) is EnergyCarrier.LPG
        plain = MeteredExchange(lt.EnergyBalanceCarrier.NATURAL_GAS, "GasFromGrid")
        assert MeterExchangeBilling.billing_carrier_of(plain) is EnergyCarrier.NATURAL_GAS

    def test_missing_meter_output_leaves_the_carrier_unbilled(self):
        """A meter whose declared import output is absent produces no billing determinants."""
        inputs = _build_inputs([_Wrapper(ElectricityMeter())], [], pd.DataFrame(), _SimulationParameters())
        assert inputs.billing == []

    def test_power_series_in_watt_scales_power_and_energy_units_and_refuses_others(self):
        """Catches `MeterExchangeBilling.power_series_in_watt` mis-scaling kW, Wh, kWh or accepting Celsius."""
        frame = _results_frame([("val", [2.0, 4.0])])
        w_series = MeterExchangeBilling.power_series_in_watt(
            "Meter", "Col", [_Output("Meter", "Col", unit=lt.Units.WATT)], frame, 900
        )
        assert w_series is not None and w_series.tolist() == pytest.approx([2.0, 4.0])
        kw_series = MeterExchangeBilling.power_series_in_watt(
            "Meter", "Col", [_Output("Meter", "Col", unit=lt.Units.KILOWATT)], frame, 900
        )
        assert kw_series is not None and kw_series.tolist() == pytest.approx([2000.0, 4000.0])
        wh_series = MeterExchangeBilling.power_series_in_watt(
            "Meter", "Col", [_Output("Meter", "Col", unit=lt.Units.WATT_HOUR)], frame, 900
        )
        assert wh_series is not None and wh_series.tolist() == pytest.approx([8.0, 16.0])
        kwh_series = MeterExchangeBilling.power_series_in_watt(
            "Meter", "Col", [_Output("Meter", "Col", unit=lt.Units.KWH)], frame, 900
        )
        assert kwh_series is not None and kwh_series.tolist() == pytest.approx([8000.0, 16000.0])
        with pytest.raises(CostDataError, match="cannot be converted to power in W"):
            MeterExchangeBilling.power_series_in_watt(
                "Meter", "Col", [_Output("Meter", "Col", unit=lt.Units.CELSIUS)], frame, 900
            )


class TestPeakExtraction:
    """`_peaks_from_power_series` bakes the 15-minute billing grid into extraction (§8.4)."""

    def test_monthly_and_annual_peaks_of_a_synthetic_series(self):
        """48 quarter-hour values -> 12 monthly peaks over 4 intervals each."""
        # Ramp 1..48 kW: the maximum of every 4-interval block is 4, 8, ... 48 kW.
        series = pd.Series([value * 1000.0 for value in range(1, 49)])
        monthly, annual = _peaks_from_power_series(series, seconds_per_timestep=900)
        assert monthly == pytest.approx([4.0 * (month + 1) for month in range(12)])
        assert annual == pytest.approx(48.0)

    def test_peaks_are_interval_means_not_instantaneous(self):
        """Three 5-minute steps average into one 15-minute billing interval."""
        series = pd.Series([0.0, 0.0, 3000.0, 1000.0, 1000.0, 1000.0])
        monthly, annual = _peaks_from_power_series(series, seconds_per_timestep=300)
        assert annual == pytest.approx(1.0)  # both intervals average to 1 kW
        assert monthly == pytest.approx([1.0, 1.0])

    def test_trailing_intervals_are_not_dropped_when_twelve_does_not_divide_them(self):
        """The last block absorbs the remainder, so a peak in the tail is still billed (§8.4).

        A partial-year run rarely produces a multiple of twelve billing intervals. Floor division
        used to size the blocks and then truncate to twelve, which discarded every interval past
        the twelfth block — the last days of the run, capacity charge and all. With 35 intervals
        the blocks are three wide (ceil), the twelfth holds the final two, and the global maximum
        sitting on the very last interval reappears as the last monthly peak.
        """
        series = pd.Series([value * 1000.0 for value in range(1, 36)])
        monthly, annual = _peaks_from_power_series(series, seconds_per_timestep=900)
        assert annual == pytest.approx(35.0)
        assert len(monthly) == 12
        assert monthly[-1] == pytest.approx(35.0)
        assert max(monthly) == pytest.approx(annual)

    def test_timestep_not_dividing_the_billing_interval_yields_no_peaks(self):
        """Hourly timesteps cannot resolve a 15-minute peak."""
        series = pd.Series([1000.0] * 24)
        assert _peaks_from_power_series(series, seconds_per_timestep=3600) == ([], 0.0)


class TestUnresolvedSubjects:
    """A component the adapter recognizes but cannot describe fails the run (issues #2, #3, D7)."""

    def test_registered_extractor_returning_nothing_blocks_the_evaluation(self):
        """A boiler burning an unmapped fuel is an unresolved subject, not a silent drop (#2).

        `GenericBoiler` is in the adapter's extractor table, so the component counts as PRICED and
        never appears among the undeclared components; its extractor nevertheless returns None for
        a carrier that has no boiler asset class. The whole component used to vanish from the cost
        model at that point, with nothing anywhere saying so.
        """
        boiler = GenericBoiler(energy_carrier=lt.LoadTypes.ELECTRICITY, component_name="MysteryBoiler")
        inputs = _build_inputs([_Wrapper(boiler)], [], pd.DataFrame(), _SimulationParameters())
        assert inputs.cost_facts == []
        assert [item.subject for item in inputs.unresolved_subjects] == ["MysteryBoiler"]
        message = _fail_evaluation(inputs)
        assert "MysteryBoiler" in message
        assert "GenericBoiler" in message  # the reason names the registered class ...
        assert "no partial cost results" in message  # ... and it is the D7 refusal

    def test_a_boiler_with_a_mapped_fuel_still_prices(self):
        """The counterpart: a fuel the table knows yields facts and no unresolved subject."""
        inputs = _build_inputs(
            [_Wrapper(GenericBoiler(energy_carrier=lt.LoadTypes.OIL))], [], pd.DataFrame(), _SimulationParameters()
        )
        assert inputs.unresolved_subjects == []
        assert inputs.cost_facts[0].facts.asset_class is ComponentType.OIL_HEATER
        assert inputs.cost_facts[0].facts.size == pytest.approx(12.0)

    def test_all_metered_balance_carriers_map_to_a_pricing_carrier(self):
        """Every carrier accepted by `MeteredExchange` maps to a pricing `EnergyCarrier`."""
        from hisim.contracts.energy_ports import EnergyPort

        expected = {
            lt.EnergyBalanceCarrier.ELECTRICITY: EnergyCarrier.ELECTRICITY,
            lt.EnergyBalanceCarrier.NATURAL_GAS: EnergyCarrier.NATURAL_GAS,
            lt.EnergyBalanceCarrier.HEATING_OIL: EnergyCarrier.HEATING_OIL,
            lt.EnergyBalanceCarrier.PELLETS: EnergyCarrier.PELLETS,
            lt.EnergyBalanceCarrier.WOOD_CHIPS: EnergyCarrier.WOOD_CHIPS,
            lt.EnergyBalanceCarrier.HYDROGEN: EnergyCarrier.HYDROGEN,
            lt.EnergyBalanceCarrier.DIESEL: EnergyCarrier.DIESEL,
            lt.EnergyBalanceCarrier.DISTRICT_HEAT: EnergyCarrier.DISTRICT_HEATING,
        }
        assert set(expected) == set(EnergyPort.METERED_CARRIERS)
        for balance_carrier, pricing_carrier in expected.items():
            exchange = MeteredExchange(balance_carrier, "ImportCol")
            assert MeterExchangeBilling.billing_carrier_of(exchange) is pricing_carrier

    def test_a_meter_output_missing_from_the_run_blocks_instead_of_unbilling_the_carrier(self):
        """A declared exchange column the run does not contain is an unresolved subject, not a warning."""
        inputs = _build_inputs(
            [_Wrapper(ElectricityMeter())],
            [_Output("ElectricityMeter", "ElectricityToGridInWatt", unit=lt.Units.WATT)],
            _results_frame([("sold", [500.0] * 24)]),
            _SimulationParameters(seconds_per_timestep=900),
        )
        assert inputs.billing == []
        assert [item.subject for item in inputs.unresolved_subjects] == ["ElectricityMeter"]
        message = _fail_evaluation(inputs)
        assert "ElectricityFromGridInWatt" in message
        assert "no partial cost results" in message

    def test_a_meter_missing_its_declared_export_column_blocks_too(self):
        """Missing a declared export column blocks instead of silently billing zero feed-in."""
        inputs = _build_inputs(
            [_Wrapper(ElectricityMeter())],
            [_Output("ElectricityMeter", "ElectricityFromGridInWatt", unit=lt.Units.WATT)],
            _results_frame([("bought", [1000.0] * 24)]),
            _SimulationParameters(seconds_per_timestep=900),
        )
        assert inputs.billing == []
        assert "ElectricityToGridInWatt" in _fail_evaluation(inputs)

    def test_a_flow_hook_missing_the_electricity_exchange_power_column_blocks(self):
        """Even when `get_energy_flow_facts` supplies kWh, a missing electricity import column blocks capacity peaks."""
        meter = ElectricityMeter()
        meter.get_energy_flow_facts = _CountingFlowHook(bought_in_kwh=10.0)
        inputs = _build_inputs(
            [_Wrapper(meter)],
            [_Output("ElectricityMeter", "ElectricityToGridInWatt", unit=lt.Units.WATT)],
            _results_frame([("sold", [500.0] * 24)]),
            _SimulationParameters(seconds_per_timestep=900),
        )
        assert inputs.billing == []
        assert "ElectricityFromGridInWatt" in _fail_evaluation(inputs)

    def test_the_extraction_failure_survives_the_written_extract(self, tmp_path):
        """`economic_inputs.json` records the failure, so re-pricing hits the same wall (W1.1)."""
        from hisim.economics.serialization import read_inputs, write_inputs

        inputs = _build_inputs(
            [_Wrapper(GenericBoiler(energy_carrier=lt.LoadTypes.ELECTRICITY, component_name="Odd"))],
            [],
            pd.DataFrame(),
            _SimulationParameters(),
        )
        write_inputs(inputs, str(tmp_path))
        with open(tmp_path / "economic_inputs.json", encoding="utf-8") as file:
            written = json.load(file)
        assert [item["subject"] for item in written["unresolved_subjects"]] == ["Odd"]
        reloaded = read_inputs(str(tmp_path))
        assert [item.subject for item in reloaded.unresolved_subjects] == ["Odd"]
        assert "Odd" in _fail_evaluation(reloaded)


class TestEnergyFlowHookAdoption:
    """`get_energy_flow_facts` wins when implemented; `metered_exchanges()` bills every other meter."""

    _ALL_OUTPUTS: ClassVar = [
        _Output("ElectricityMeter", "ElectricityFromGridInWatt", unit=lt.Units.WATT),
        _Output("ElectricityMeter", "ElectricityToGridInWatt", unit=lt.Units.WATT),
    ]

    @classmethod
    def _frame(cls):
        """The results frame both paths read: 25 kWh bought, 12 kWh sold, an 8 kW peak."""
        return _results_frame(
            [
                ("bought_w", [4000.0] * 23 + [8000.0]),
                ("sold_w", [2000.0] * 24),
            ]
        )

    def test_the_hook_is_consulted_and_wins_over_the_output_columns(self):
        """A declared flow is billed; the frame's columns are not summed behind its back."""
        meter = ElectricityMeter()
        meter.get_energy_flow_facts = _CountingFlowHook(bought_in_kwh=111.0, sold_in_kwh=7.0)
        inputs = _build_inputs(
            [_Wrapper(meter)],
            self._ALL_OUTPUTS,
            self._frame(),
            _SimulationParameters(seconds_per_timestep=900),
        )
        assert meter.get_energy_flow_facts.calls == 1
        determinants = inputs.billing[0]
        assert determinants.carrier is EnergyCarrier.ELECTRICITY
        assert determinants.energy_bought_in_kwh == pytest.approx(111.0)
        assert determinants.energy_sold_in_kwh == pytest.approx(7.0)

    def test_the_hook_keeps_the_peaks_from_the_electricity_exchange(self):
        """`EnergyFlowFacts` cannot carry peaks, so they come from the declared electricity exchange."""
        meter = ElectricityMeter()
        meter.get_energy_flow_facts = _CountingFlowHook(bought_in_kwh=111.0)
        inputs = _build_inputs(
            [_Wrapper(meter)],
            self._ALL_OUTPUTS,
            self._frame(),
            _SimulationParameters(seconds_per_timestep=900),
        )
        assert inputs.billing[0].annual_peak_in_kw == pytest.approx(8.0)

    def test_a_meter_without_the_hook_is_billed_from_metered_exchanges(self):
        """Without the hook, `metered_exchanges()` gives the kWh and peaks."""
        inputs = _build_inputs(
            [_Wrapper(ElectricityMeter())],
            self._ALL_OUTPUTS,
            self._frame(),
            _SimulationParameters(seconds_per_timestep=900),
        )
        determinants = inputs.billing[0]
        assert determinants.energy_bought_in_kwh == pytest.approx(25.0)
        assert determinants.energy_sold_in_kwh == pytest.approx(12.0)
        assert determinants.annual_peak_in_kw == pytest.approx(8.0)

    def test_a_declared_fuel_flow_reaches_the_billing_determinants_untouched(self):
        """A hook declares kWh and kWh is what gets billed — nothing rescales it (D26)."""
        meter = FuelMeter()
        meter.get_energy_flow_facts = lambda all_outputs, results: EnergyFlowFacts(
            carrier=EnergyCarrier.HEATING_OIL, energy_bought_in_kwh=50.0
        )
        inputs = _build_inputs([_Wrapper(meter)], [], pd.DataFrame(), _SimulationParameters())
        assert inputs.billing[0].energy_bought_in_kwh == pytest.approx(50.0)


class TestFaithfulness:
    """The written file is a pure simulation extract (W1.1) — no cost-database filtering."""

    def test_unresolvable_subject_is_written_and_then_fails_the_evaluation(self, tmp_path):
        """The file holds every extracted subject; evaluating it is a hard error (§8, D7)."""
        from hisim.economics.database import CostDatabase
        from hisim.economics.evaluator import EconomicEvaluator, UnresolvableSubjectsError, require_resolvable_subjects
        from hisim.economics.parameters import EconomicParameters
        from hisim.economics.serialization import write_inputs

        database = CostDatabase()
        assert not database.has_device_entry(ComponentType.WINDTURBINE, "DE")  # premise of the test
        components = [
            _Wrapper(FakeHeatPump("Priceable")),
            _Wrapper(FakeHeatPump("Unpriceable", asset_class=ComponentType.WINDTURBINE)),
        ]
        inputs = _build_inputs(components, [], pd.DataFrame(), _SimulationParameters())
        write_inputs(inputs, str(tmp_path))

        with open(tmp_path / "economic_inputs.json", encoding="utf-8") as file:
            written = json.load(file)
        assert [item["subject"] for item in written["cost_facts"]] == ["Priceable", "Unpriceable"]

        evaluator = EconomicEvaluator(database, EconomicParameters(country="DE", price_basis_year=2024))
        with pytest.raises(UnresolvableSubjectsError) as raised:
            require_resolvable_subjects(inputs, evaluator)
        message = str(raised.value)
        assert "Unpriceable" in message  # the blocked subject is named ...
        assert "windturbine" in message.lower()  # ... with the database's reason
        assert "  - Priceable:" not in message  # the resolvable subject is not blamed
        assert [problem.subject for problem in raised.value.problems] == ["Unpriceable"]
        # The caller's inputs (the object that was written) are untouched.
        assert len(inputs.cost_facts) == 2


class TestRealElectricityMeterBillsFromMeteredExchanges:
    """`ElectricityMeter` drops `get_energy_flow_facts` and bills from `metered_exchanges()`."""

    def _meter(self):
        """A real `ElectricityMeter` constructed with a standard config."""
        from hisim.components.electricity_meter import ElectricityMeter as RealElectricityMeter, ElectricityMeterConfig
        from hisim.simulationparameters import SimulationParameters

        return RealElectricityMeter(
            my_simulation_parameters=SimulationParameters.one_day_only(year=2024, seconds_per_timestep=900),
            config=ElectricityMeterConfig.preset_standard("ElectricityMeter"),
        )

    def test_electricity_meter_does_not_override_get_energy_flow_facts(self):
        """Catches the retired `ElectricityMeter.get_energy_flow_facts` override returning."""
        from hisim.components.electricity_meter import ElectricityMeter as RealElectricityMeter

        assert "get_energy_flow_facts" not in vars(RealElectricityMeter)

    def test_real_electricity_meter_exchanges_yield_both_flows_and_peaks(self):
        """Both W exchange outputs integrate to kWh and compute 15-minute capacity peaks."""
        meter = self._meter()
        outputs = [
            _Output("ElectricityMeter", meter.ElectricityFromGridInWatt, unit=lt.Units.WATT),
            _Output("ElectricityMeter", meter.ElectricityToGridInWatt, unit=lt.Units.WATT),
        ]
        frame = pd.DataFrame({0: [4000.0, 8000.0], 1: [2000.0, 2000.0]})

        inputs = _build_inputs(
            [_Wrapper(meter)], outputs, frame, _SimulationParameters(seconds_per_timestep=900)
        )

        assert inputs.unresolved_subjects == []
        assert len(inputs.billing) == 1
        assert inputs.billing[0].energy_bought_in_kwh == pytest.approx(3.0)
        assert inputs.billing[0].energy_sold_in_kwh == pytest.approx(1.0)
        assert inputs.billing[0].annual_peak_in_kw == pytest.approx(8.0)

    @pytest.mark.parametrize("missing", ["ElectricityFromGridInWatt", "ElectricityToGridInWatt"])
    def test_a_missing_exchange_column_becomes_an_unresolved_subject(self, missing):
        """Catches a missing import or export exchange column silently billing as zero."""
        meter = self._meter()
        present = [name for name in (meter.ElectricityFromGridInWatt, meter.ElectricityToGridInWatt) if name != missing]
        outputs = [_Output("ElectricityMeter", name, unit=lt.Units.WATT) for name in present]
        frame = pd.DataFrame({0: [4000.0, 4000.0]})

        inputs = _build_inputs(
            [_Wrapper(meter)], outputs, frame, _SimulationParameters(seconds_per_timestep=900)
        )

        assert inputs.billing == []
        assert [item.subject for item in inputs.unresolved_subjects] == ["ElectricityMeter"]
        assert missing in inputs.unresolved_subjects[0].reason
        assert "D7" in inputs.unresolved_subjects[0].reason


def _component_source_files(directory: str):
    """Yield ``(dotted module name, absolute path)`` for every ``.py`` file under `hisim/components`.

    A component is sometimes a file (``electricity_meter.py``) and sometimes a directory
    (``building/``, ``generic_chp/``), so a scan of top-level ``*.py`` files misses package
    submodules.
    """
    for parent, directory_names, file_names in os.walk(directory):
        directory_names[:] = sorted(name for name in directory_names if name != "__pycache__")
        relative_parent = os.path.relpath(parent, directory)
        for file_name in sorted(file_names):
            if not file_name.endswith(".py"):
                continue
            parts = [] if relative_parent == "." else relative_parent.split(os.sep)
            yield ".".join(parts + [file_name[:-3]]), os.path.join(parent, file_name)


def _collect_priced_and_meter_classes() -> Tuple[
    List[Type[Component]], List[Type[Component]], Dict[str, List[ast.ClassDef]]
]:
    """Scan `hisim/components` for every concrete `PRICED` and `METER` `Component` subclass and class ASTs.

    The AST map is indexed by class name from the source tree rather than via `inspect.getsourcelines`
    so component packages that pin ``__module__`` to their package (such as `PVSystem` and `SimpleCHP`)
    are still inspected faithfully.
    """
    directory = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hisim", "components"
    )
    ast_by_name: Dict[str, List[ast.ClassDef]] = {}
    priced: List[Type[Component]] = []
    meters: List[Type[Component]] = []
    seen: Set[Type[Component]] = set()

    for module_name, path in _component_source_files(directory):
        with open(path, encoding="utf-8") as file:
            tree = ast.parse(file.read(), filename=path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                ast_by_name.setdefault(node.name, []).append(node)
        import_name = (
            f"hisim.components.{module_name[:-9]}"
            if module_name.endswith(".__init__")
            else f"hisim.components.{module_name}"
        )
        module = importlib.import_module(import_name)
        for obj in vars(module).values():
            if not (isinstance(obj, type) and issubclass(obj, Component) and obj is not Component):
                continue
            if obj in seen or not obj.__module__.startswith("hisim.components"):
                continue
            seen.add(obj)
            relevance = getattr(obj, "cost_relevance", None)
            if relevance == CostRelevance.PRICED:
                priced.append(obj)
            elif relevance == CostRelevance.METER:
                meters.append(obj)
    return priced, meters, ast_by_name


def _declares_energy_port_or_fluid_loop(
    component_class: Type[Component], ast_by_name: Dict[str, List[ast.ClassDef]]
) -> bool:
    """Return whether `component_class` or one of its component bases declares an `EnergyPort` or `FluidLoop`."""
    for base in component_class.__mro__:
        if base in (Component, object):
            break
        for class_node in ast_by_name.get(base.__name__, ()):
            for node in ast.walk(class_node):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                if isinstance(fn, ast.Attribute) and fn.attr in ("add_output", "add_input"):
                    if any(kw.arg in ("energy_port", "fluid_loop") for kw in node.keywords):
                        return True
                if isinstance(fn, ast.Name) and fn.id in ("EnergyPort", "FluidLoop"):
                    return True
                if isinstance(fn, ast.Attribute) and fn.attr in ("EnergyPort", "FluidLoop"):
                    return True
    return False


def _is_energy_port_exempt(component_class: Type[Component]) -> bool:
    """Return whether `component_class` is exempt from declaring energy ports (controllers or stated reason)."""
    kinds = [
        base.__dict__["COMPONENT_KIND"]
        for base in component_class.__mro__
        if "COMPONENT_KIND" in base.__dict__
    ]
    kind = kinds[0] if len(kinds) == 1 and isinstance(kinds[0], ComponentKind) else None
    if kind in (ComponentKind.L1_CONTROLLER, ComponentKind.L2_CONTROLLER):
        return True
    return isinstance(getattr(component_class, "ENERGY_PORTS_EXEMPT_BECAUSE", None), str)


class TestPricedAndMeterComponentsDeclarePortsOrExchanges:
    """Every `PRICED` or `METER` component class declares energy ports, a fluid loop or a metered exchange.

    Replaces the class-name table binding check: the cost engine now reads electricity balance flows,
    delivered heat and heat-cost shares directly from the energy balance's declared ports and metered
    exchanges, so any newly added `PRICED` physics component or `METER` that forgets its declarations
    is caught immediately rather than silently missing from the balance or aborting a run.
    """

    #: Legacy meter class with no `metered_exchanges` (used by no setup; intentionally unbilled
    #: per decision D7, its adapter billing row was removed in hisim-economics-ports-25a0.4).
    LEGACY_METERS_WITHOUT_EXCHANGE = frozenset({"HeatingMeter"})

    def test_every_priced_component_declares_energy_ports_or_is_exempt_by_kind(self):
        """Catches a new `PRICED` physics component that declares neither energy ports nor fluid loops."""
        priced, _meters, ast_by_name = _collect_priced_and_meter_classes()
        assert len(priced) >= 20, "scan found unexpectedly few PRICED components"
        missing = sorted(
            f"{cls.__name__} ({cls.__module__})"
            for cls in priced
            if not _declares_energy_port_or_fluid_loop(cls, ast_by_name)
            and not _is_energy_port_exempt(cls)
        )
        assert not missing, (
            "These PRICED component classes declare neither an EnergyPort/FluidLoop nor an "
            "energy-port exemption (controller kind or ENERGY_PORTS_EXEMPT_BECAUSE): "
            + ", ".join(missing)
        )

    def test_every_meter_component_declares_metered_exchanges(self):
        """Catches a `METER` component that does not override `Component.metered_exchanges`."""
        _priced, meters, _ast_by_name = _collect_priced_and_meter_classes()
        assert len(meters) >= 3, "scan found unexpectedly few METER components"
        missing = sorted(
            f"{cls.__name__} ({cls.__module__})"
            for cls in meters
            if cls.metered_exchanges is Component.metered_exchanges
            and cls.__name__ not in self.LEGACY_METERS_WITHOUT_EXCHANGE
        )
        assert not missing, (
            "These METER component classes do not override Component.metered_exchanges(): "
            + ", ".join(missing)
        )

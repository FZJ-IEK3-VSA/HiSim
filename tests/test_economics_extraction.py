"""Unit tests for the simulation-extraction side of seam 1 (roadmap/cost-spec-v2.md §2.1, W1.5).

Everything here runs against hand-built component stubs and an in-memory results frame — the
same objects the postprocessing bridge sees, without any simulator machinery. The concern is
purely "are the right physical quantities extracted", never "are they priced correctly".

**Surface.** `bridge.build_evaluation_inputs` and `adapter.py`: the layer that reads a finished
run's component objects, configs and result columns and produces `EvaluationInputs`. W1.5 called
this out as the inverted risk of the module — extraction was the *least*-tested layer, covered
only transitively by the one `extendedbase` simulation test — and this file is the answer to it.

**How it covers it.** The meters are the real ones (`RealMeters`), with a results frame written by
hand for the outputs they declare, so a meter that renames an output or changes its unit fails here.
The priced devices are fakes such as `FakeHeatPump`, which implement exactly the attributes the
bridge reads. Expected values are worked out by hand from the inputs (4000 W over 900 s -> 1 kWh; a
1..48 kW ramp -> monthly maxima 4, 8, ... 48 kW), never read from a golden file. The cost database is
read only where a test needs a price, a feed-in rate or a missing device entry.

**Error class.** A failure here means "wrong physical quantities in" (cost-spec-v2 §2.1) —
energy summed over the wrong column, a unit conversion lost, a peak window mis-derived, a subject
silently dropped. Pricing bugs live one seam downstream and cannot fail these tests; conversely,
if this file is green, an implausible cost result is a data or formula problem, not an extraction
problem. `TestFaithfulness` additionally pins the W1.1/D7 policy that `economic_inputs.json` is a
*pure* extract: written first and unconditionally, with the resolvability check strictly
downstream of it and hard-failing rather than dropping subjects.

`TestUnresolvedSubjects` covers the ways a component could vanish from the costs without a word: an
extractor that returns nothing for a component it knows, a meter that declares no exchange, one whose
output the run does not have, and one that calls itself free of cost although it counts bought energy.
Each becomes an `UnresolvedSubject` that names the component and stops the evaluation.

So does a component that declares no `cost_relevance`, which is why every stub in this file has one.
`FakeController` lacks it on purpose, being the defect under test, and `FakeFreeOfCostController` shows
that a component declared to cost nothing still costs nothing.
"""

import ast
import datetime
import importlib
import json
import os
from typing import Any, Dict, List, Sequence, Set, Tuple, Type

import pandas as pd
import pytest

from hisim import loadtypes as lt
from hisim.component import Component, ComponentKind
from hisim.components.electricity_meter import ElectricityMeter, ElectricityMeterConfig
from hisim.components.fuel_meter import FuelMeter, FuelMeterConfig
from hisim.components.gas_meter import GasMeter, GasMeterConfig
from hisim.components.heating_meter import HeatingMeter, HeatingMeterConfig
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts, CostRelevance
from hisim.contracts.energy_ports import MeteredExchange
from hisim.contracts.port_energies import PortEnergies
from hisim.economics import adapter
from hisim.economics.bridge import _metered_energy_in_kwh, _peaks_from_power_series, build_evaluation_inputs
from hisim.economics.calculators.energy import default_contract
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.facts import BillingDeterminants
from hisim.economics.tariffs import apply_tariff
from hisim.loadtypes import ComponentType, Units
from hisim.postprocessing.energy_balance.ports import DeclaredPorts
from hisim.simulationparameters import SimulationParameters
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

    `unit` is the unit the column is converted from, watt-hours unless the test says otherwise.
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


class RealMeters:
    """The meters of HiSim as a setup builds them, and the results frame of a run they stand in."""

    @staticmethod
    def parameters(seconds_per_timestep: int = 900) -> SimulationParameters:
        """One day of 2024 at the given step."""
        return SimulationParameters.one_day_only(year=2024, seconds_per_timestep=seconds_per_timestep)

    @classmethod
    def electricity(cls) -> ElectricityMeter:
        """The electricity meter, which counts the grid's import and export in W."""
        return ElectricityMeter(my_simulation_parameters=cls.parameters(), config=ElectricityMeterConfig.preset_standard("ElectricityMeter"))

    @classmethod
    def fuel(cls, fuel: lt.LoadTypes) -> FuelMeter:
        """The meter of a fuel or of district heat, which counts in Wh."""
        config = FuelMeterConfig.preset_standard("FuelMeter")
        config.fuel_loadtype = fuel
        config.heating_value_of_fuel_in_kwh_per_liter = None
        config.fuel_density_in_kg_per_m3 = None
        return FuelMeter(my_simulation_parameters=cls.parameters(), config=config)

    @classmethod
    def gas(cls, gas: lt.LoadTypes, supply: lt.GasSupply = lt.GasSupply.NETWORK) -> GasMeter:
        """The gas meter, which counts both directions in Wh."""
        config = GasMeterConfig.preset_standard("GasMeter")
        config.gas_loadtype = gas
        config.gas_supply = supply
        return GasMeter(my_simulation_parameters=cls.parameters(), config=config)

    @classmethod
    def heating(cls) -> HeatingMeter:
        """The meter of the heat handed over inside the house."""
        return HeatingMeter(my_simulation_parameters=cls.parameters(), config=HeatingMeterConfig.preset_standard("HeatingMeter"))

    @staticmethod
    def frame(meter: Component, series_by_output: Dict[str, Sequence[float]]) -> pd.DataFrame:
        """The results frame of the meter's own outputs: the given series, and zeros for every other output."""
        steps = len(next(iter(series_by_output.values())))
        assert set(series_by_output) <= {output.field_name for output in meter.outputs}
        return pd.DataFrame({column: series_by_output.get(output.field_name, [0.0] * steps) for column, output in enumerate(meter.outputs)})


class FakeMeteringDevice(NamedComponentSource):
    """A photovoltaic system of a given size that declares the exchanges a test gives it.

    It stands for what no component of HiSim does: a priced device that meters as well, or one of size 0 that
    nevertheless counted energy.
    """

    cost_relevance = CostRelevance.PRICED

    def __init__(self, exchanges: Tuple[MeteredExchange, ...], size_in_kilowatt: float = 5.0) -> None:
        """Take the exchanges it declares and its size."""
        self.component_name = "Device"
        self.config = _Config()
        self._exchanges = exchanges
        self._size_in_kilowatt = size_in_kilowatt

    def get_cost_facts(self) -> ComponentCostFacts:
        """A photovoltaic system of the size given; at 0 kW the adapter reports it as not installed."""
        return ComponentCostFacts(asset_class=ComponentType.PV, size=self._size_in_kilowatt, size_unit=Units.KILOWATT)

    def metered_exchanges(self) -> Tuple[MeteredExchange, ...]:
        """The exchanges the test gave."""
        return self._exchanges


class FakeMeter(FakeMeteringDevice):
    """The same device declared as a meter, which without an exchange has forgotten what it is there for."""

    cost_relevance = CostRelevance.METER


class FakeFreeOfCostMeter(FakeMeteringDevice):
    """The same device declared to cost nothing, which contradicts any exchange it declares."""

    cost_relevance = CostRelevance.FREE_OF_COST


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
        device = FakeMeteringDevice((MeteredExchange(lt.EnergyBalanceCarrier.ELECTRICITY, "Import"),), size_in_kilowatt=0.0)
        inputs = _build_inputs(
            [_Wrapper(device)], [_Output("Device", "Import")], _results_frame([("import", [0.0, 0.0])]), _SimulationParameters()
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
        exchanges = (
            MeteredExchange(lt.EnergyBalanceCarrier.HEATING_OIL, "Oil"),
            MeteredExchange(lt.EnergyBalanceCarrier.ELECTRICITY, "Import"),
        )
        inputs = _build_inputs(
            [_Wrapper(FakeMeteringDevice(exchanges, size_in_kilowatt=0.0))],
            [_Output("Device", "Oil"), _Output("Device", "Import")],
            _results_frame([("oil", [0.0, 0.0]), ("import", [1000.0, 234.0])]),
            _SimulationParameters(),
        )
        assert inputs.cost_facts == []
        assert inputs.billing == []  # not billed, which is the whole point
        assert [item.subject for item in inputs.unresolved_subjects] == ["Device"]
        reason = inputs.unresolved_subjects[0].reason
        assert "zero size" in reason
        assert "energy_bought_in_kwh" in reason  # the field that contradicts it, by name
        message = _fail_evaluation(inputs)
        assert "Device" in message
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
        """One simulated day of a 365-day year -> 1/365; a full year, a leap year included -> 1.0."""
        one_day = _build_inputs([], [], pd.DataFrame(), _SimulationParameters(days=1))
        assert one_day.simulated_period_fraction == pytest.approx(1.0 / 365.0)
        assert one_day.simulation_year == 2024
        full_year = _build_inputs([], [], pd.DataFrame(), _SimulationParameters(days=365))
        assert full_year.simulated_period_fraction == pytest.approx(1.0)
        leap_year = _build_inputs([], [], pd.DataFrame(), _SimulationParameters(days=366))
        assert leap_year.simulated_period_fraction == pytest.approx(1.0)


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
    """What a meter declares and counts -> `BillingDeterminants`."""

    @pytest.mark.parametrize(
        ("unit", "seconds_per_timestep", "carrier", "value", "energy_in_kwh"),
        [
            (lt.Units.WATT, 900, lt.EnergyBalanceCarrier.ELECTRICITY, 4000.0, 1.0),  # 4 kW for a quarter of an hour
            (lt.Units.WATT, 3600, lt.EnergyBalanceCarrier.ELECTRICITY, 4000.0, 4.0),  # 4 kW for an hour
            (lt.Units.KILOWATT, 900, lt.EnergyBalanceCarrier.ELECTRICITY, 4.0, 1.0),
            (lt.Units.WATT_HOUR, 900, lt.EnergyBalanceCarrier.HEATING_OIL, 1500.0, 1.5),  # an energy, whatever the step
            (lt.Units.KWH, 60, lt.EnergyBalanceCarrier.PELLETS, 1.5, 1.5),
            (lt.Units.KWH_PER_TIMESTEP, 60, lt.EnergyBalanceCarrier.PELLETS, 1.5, 1.5),
            (lt.Units.JOULE, 900, lt.EnergyBalanceCarrier.DISTRICT_HEAT, 7.2e6, 2.0),  # 3.6 MJ are 1 kWh
            (lt.Units.KILOJOULE, 900, lt.EnergyBalanceCarrier.DISTRICT_HEAT, 7200.0, 2.0),
            (lt.Units.KG_PER_SEC, 900, lt.EnergyBalanceCarrier.PELLETS, 0.002, 9.0),  # 1.8 kg of 5 kWh/kg
        ],
    )
    def test_a_metered_column_is_converted_by_its_declared_unit(
        self, unit: lt.Units, seconds_per_timestep: int, carrier: lt.EnergyBalanceCarrier, value: float, energy_in_kwh: float
    ) -> None:
        """Every unit the energy balance reads is billed as well, and the column is found by its position."""
        outputs = [_Output("Meter", "Other"), _Output("Meter", "Import", unit=unit)]
        frame = _results_frame([("other", [9.0, 9.0]), ("import", [value, 0.0])])
        energy = _metered_energy_in_kwh("Meter", "Import", carrier, outputs, frame, seconds_per_timestep)
        assert energy.tolist() == pytest.approx([energy_in_kwh, 0.0])

    @pytest.mark.parametrize("output, reason", [("InCelsius", "InCelsius of the meter Meter cannot be billed"), ("Missing", "output Missing")])
    def test_a_column_that_gives_no_energy_is_refused(self, output: str, reason: str) -> None:
        """A temperature is no energy, and an output the run lacks gives none: neither is billed as 0 kWh."""
        outputs = [_Output("Meter", "InCelsius", unit=lt.Units.CELSIUS)]
        with pytest.raises(CostDataError, match=reason):
            _metered_energy_in_kwh("Meter", output, lt.EnergyBalanceCarrier.ELECTRICITY, outputs, _results_frame([("a", [1.0, 2.0])]), 900)

    @pytest.mark.parametrize(
        ("seconds_per_timestep", "bought_in_kwh", "sold_in_kwh", "peak_in_kw"),
        [(900, 25.0, 12.0, 8.0), (3600, 100.0, 48.0, 0.0)],  # an hourly step cannot resolve a peak over 15 minutes
    )
    def test_the_electricity_meter_yields_bought_sold_and_peaks(
        self, seconds_per_timestep: int, bought_in_kwh: float, sold_in_kwh: float, peak_in_kw: float
    ) -> None:
        """23 steps at 4 kW and one at 8 kW drawn, 24 steps at 2 kW fed in: 100 kWh and 48 kWh in hours, a quarter of it in quarter hours."""
        meter = RealMeters.electricity()
        frame = RealMeters.frame(
            meter, {meter.ElectricityFromGridInWatt: [4000.0] * 23 + [8000.0], meter.ElectricityToGridInWatt: [2000.0] * 24}
        )
        inputs = _build_inputs([_Wrapper(meter)], meter.outputs, frame, _SimulationParameters(seconds_per_timestep=seconds_per_timestep))
        (determinants,) = inputs.billing
        assert determinants.carrier is EnergyCarrier.ELECTRICITY
        assert determinants.energy_bought_in_kwh == pytest.approx(bought_in_kwh)
        assert determinants.energy_sold_in_kwh == pytest.approx(sold_in_kwh)
        assert determinants.annual_peak_in_kw == pytest.approx(peak_in_kw)
        # The meter hardware itself is a priced device as well.
        assert [subject_facts.subject for subject_facts in inputs.cost_facts] == ["ElectricityMeter"]
        assert inputs.cost_facts[0].facts.asset_class is ComponentType.ELECTRICITY_METER

    @pytest.mark.parametrize(
        ("fuel", "carrier"),
        [
            (lt.LoadTypes.OIL, EnergyCarrier.HEATING_OIL),
            (lt.LoadTypes.PELLETS, EnergyCarrier.PELLETS),
            (lt.LoadTypes.WOOD_CHIPS, EnergyCarrier.WOOD_CHIPS),
            (lt.LoadTypes.DISTRICTHEATING, EnergyCarrier.DISTRICT_HEATING),
        ],
    )
    def test_the_fuel_meter_bills_every_fuel_it_counts_in_kilowatt_hours(self, fuel: lt.LoadTypes, carrier: EnergyCarrier) -> None:
        """20 steps of 1000 Wh are 20 kWh of the fuel the meter is configured for; a liter or a ton is the price's matter."""
        meter = RealMeters.fuel(fuel)
        inputs = _build_inputs([_Wrapper(meter)], meter.outputs, RealMeters.frame(meter, {meter.HeatConsumption: [1000.0] * 20}), _SimulationParameters())
        (determinants,) = inputs.billing
        assert inputs.unresolved_subjects == []
        assert (determinants.carrier, determinants.energy_sold_in_kwh) == (carrier, 0.0)
        assert determinants.energy_bought_in_kwh == pytest.approx(20.0)
        assert determinants.peak_per_billing_period_in_kw == []

    @pytest.mark.parametrize(
        ("gas", "supply", "carrier"),
        [
            (lt.LoadTypes.GAS, lt.GasSupply.NETWORK, EnergyCarrier.NATURAL_GAS),
            (lt.LoadTypes.GAS, lt.GasSupply.LPG_TANK, EnergyCarrier.LPG),
            (lt.LoadTypes.GREEN_HYDROGEN, lt.GasSupply.NETWORK, EnergyCarrier.HYDROGEN),
        ],
    )
    def test_the_gas_meter_bills_what_the_house_buys(self, gas: lt.LoadTypes, supply: lt.GasSupply, carrier: EnergyCarrier) -> None:
        """3 kWh taken and 0.5 kWh passed out are billed under the carrier the supply names."""
        meter = RealMeters.gas(gas, supply)
        frame = RealMeters.frame(meter, {meter.GasFromGrid: [1000.0, 2000.0, 0.0], meter.GasToGridInWattHour: [0.0, 0.0, 500.0]})
        (determinants,) = _build_inputs([_Wrapper(meter)], meter.outputs, frame, _SimulationParameters()).billing
        assert determinants.carrier is carrier
        assert determinants.energy_bought_in_kwh == pytest.approx(3.0)
        assert determinants.energy_sold_in_kwh == pytest.approx(0.5)

    def test_gas_passed_out_earns_nothing_without_a_contract_that_pays_for_it(self) -> None:
        """The country's feed-in rate is for electricity: 100 kWh of gas sold leave the gas bill of 300 kWh as it is."""
        contract = default_contract(EnergyCarrier.NATURAL_GAS, 2024, CostDatabase(), "DE")
        without_export, with_export = (
            apply_tariff(BillingDeterminants(EnergyCarrier.NATURAL_GAS, 300.0, sold_in_kwh), contract).total().best_estimate
            for sold_in_kwh in (0.0, 100.0)
        )
        assert with_export == without_export > 0.0

    def test_a_bill_shows_the_energy_the_balance_shows(self) -> None:
        """The balance and the bill read one column by one conversion, so the two totals are the same number."""
        meter = RealMeters.electricity()
        frame = RealMeters.frame(
            meter, {meter.ElectricityFromGridInWatt: [1234.5, 77.7, 0.1], meter.ElectricityToGridInWatt: [0.3, 987.6, 11.1]}
        )
        (determinants,) = _build_inputs([_Wrapper(meter)], meter.outputs, frame, _SimulationParameters()).billing
        (reading,), faults = DeclaredPorts.read_meters(frame, meter.outputs, [meter], 900)
        assert not faults
        assert determinants.energy_bought_in_kwh == pytest.approx(float(reading.import_kilowatt_hours.sum()), rel=1e-12)
        assert determinants.energy_sold_in_kwh == pytest.approx(float(reading.export_kilowatt_hours.sum()), rel=1e-12)

    def test_a_priced_component_is_billed_from_each_exchange_it_declares(self) -> None:
        """Two exchanges give two bills beside the device's own cost, and only the electricity has a peak.

        4 steps of 4000 W and 1000 W are 4 kWh drawn and 1 kWh fed in; 4 steps of 500 Wh are 2 kWh of oil.
        """
        device = FakeMeteringDevice(
            (
                MeteredExchange(lt.EnergyBalanceCarrier.ELECTRICITY, "Import", "Export"),
                MeteredExchange(lt.EnergyBalanceCarrier.HEATING_OIL, "Oil"),
            )
        )
        outputs = [_Output("Device", "Import", unit=lt.Units.WATT), _Output("Device", "Export", unit=lt.Units.WATT), _Output("Device", "Oil")]
        frame = _results_frame([("import", [4000.0] * 4), ("export", [1000.0] * 4), ("oil", [500.0] * 4)])
        inputs = _build_inputs([_Wrapper(device)], outputs, frame, _SimulationParameters())
        assert inputs.unresolved_subjects == []
        assert [subject_facts.subject for subject_facts in inputs.cost_facts] == ["Device"]
        assert [(bill.carrier, bill.energy_bought_in_kwh, bill.energy_sold_in_kwh, bill.annual_peak_in_kw) for bill in inputs.billing] == [
            (EnergyCarrier.ELECTRICITY, pytest.approx(4.0), pytest.approx(1.0), pytest.approx(4.0)),
            (EnergyCarrier.HEATING_OIL, pytest.approx(2.0), 0.0, 0.0),
        ]

    def test_the_heating_meter_is_not_billed(self) -> None:
        """It counts heat handed over inside the house, which the generator's own carrier already pays for."""
        meter = RealMeters.heating()
        frame = RealMeters.frame(meter, {meter.HeatConsumption: [1000.0] * 10})
        inputs = _build_inputs([_Wrapper(meter)], meter.outputs, frame, _SimulationParameters())
        assert inputs.billing == [] and inputs.cost_facts == [] and inputs.unresolved_subjects == []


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

    @pytest.mark.parametrize("missing", [ElectricityMeter.ElectricityFromGridInWatt, ElectricityMeter.ElectricityToGridInWatt])
    def test_a_meter_output_missing_from_the_run_blocks_instead_of_unbilling_the_carrier(self, missing: str) -> None:
        """Import or export: a bill without the direction the run lacks would be wrong without a word."""
        meter = RealMeters.electricity()
        outputs = [output for output in meter.outputs if output.field_name != missing]
        inputs = _build_inputs([_Wrapper(meter)], outputs, pd.DataFrame({column: [500.0] * 4 for column in range(len(outputs))}), _SimulationParameters())
        assert inputs.billing == []
        assert [item.subject for item in inputs.unresolved_subjects] == ["ElectricityMeter"]
        message = _fail_evaluation(inputs)
        assert missing in message
        assert "no partial cost results" in message

    @pytest.mark.parametrize(
        ("device", "reason"),
        [
            (FakeMeter(()), "METER but no metered_exchanges"),
            (FakeFreeOfCostMeter((MeteredExchange(lt.EnergyBalanceCarrier.HEATING_OIL, "Oil"),)), "FREE_OF_COST, yet it meters heating_oil"),
        ],
    )
    def test_a_cost_role_that_contradicts_the_exchanges_blocks(self, device: FakeMeteringDevice, reason: str) -> None:
        """A meter that declares nothing to bill, and a bought fuel counted by a component that says it costs nothing."""
        inputs = _build_inputs([_Wrapper(device)], [_Output("Device", "Oil")], _results_frame([("oil", [500.0] * 4)]), _SimulationParameters())
        assert inputs.billing == []
        message = _fail_evaluation(inputs)
        assert "Device" in message and reason in message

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


class TestFaithfulness:
    """The written file is a pure simulation extract (W1.1) — no cost-database filtering."""

    def test_unresolvable_subject_is_written_and_then_fails_the_evaluation(self, tmp_path):
        """The file holds every extracted subject; evaluating it is a hard error (§8, D7)."""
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

    The cost engine reads the electricity flows, the delivered heat and the shares of the heat cost from the declared
    ports and the metered exchanges, so a new component that forgets its declaration is caught here rather than by the
    first run it stands in.
    """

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
        """Catches a `METER` component without `metered_exchanges()` of its own, which every run would refuse to bill."""
        _priced, meters, _ast_by_name = _collect_priced_and_meter_classes()
        assert {cls.__name__ for cls in meters} >= {"ElectricityMeter", "FuelMeter", "GasMeter"}
        assert [cls.__name__ for cls in meters if cls.metered_exchanges is Component.metered_exchanges] == []

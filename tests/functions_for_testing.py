"""Helper functions for testing."""
import dataclasses
from types import SimpleNamespace
from typing import Any, ClassVar, List, Optional, Sequence, Tuple, Type

import numpy as np
import pandas as pd
import yaml

from hisim.caching import CacheClient, CacheEntry
from hisim.component import ComponentOutput
from hisim.components.example_component import ExampleComponentConfig
from hisim.components.weather import WeatherConfig
from hisim.components.weather.preparation import WeatherYearSeries
from hisim.config import ComponentID, SizingContext
from hisim.energy_system.classes import ClassBinder
from hisim.energy_system.codec import ConfigValueCodec
from hisim.energy_system.configure import ConfigurationOutcome
from hisim.energy_system.document import RawDocument
from hisim.energy_system.errors import WiringRefusal
from hisim.energy_system.loader import EnergySystemReader, parse_energy_system
from hisim.energy_system.model import EnergySystemFile
from hisim.energy_system.path_resolver import PathResolver
from hisim.energy_system.record import ConfigBlockWriter
from hisim.energy_system.wiring import WiredSystem
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgCarRecord, LpgHouseholdResult
from hisim.lpg.store import LpgProfileStore
from hisim.postprocessing.energy_balance import EnergyBalanceReport
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.preparation.phase import PreparationPhase
from hisim.preparation.step import PreparationStep, UnsizedConfigView
from hisim.preparation.store import PreparedSeriesStore
from hisim.setup_rules.kinds import SetupKind
from hisim.setup_rules.registry import SetupRuleRegistry, StageFindings
from hisim.setup_rules.rule import RuleCodes, RuleStage, RuleSubject, SetupRule
from hisim.setup_rules.subjects import BoundDocument, BuiltDocument, BuiltSystem, ConfiguredDocument, LoadedDocument, RunResults
from hisim.sim_repository import SimRepository
from hisim.simulationparameters import SimulationParameters

#: Conditioned floor area of the default TABULA building (``BuildingConfig.preset_german_single_family_home``,
#: building code ``DE.N.SFH.05.Gen.ReEx.001.002``) in m². The two example components size
#: fields from this fact, and the tests below resolve their configs against exactly this
#: value, which is what keeps their numbers identical to the literals the modules used to
#: carry (45 J/K/m² x 121.2 m² = 5454.0 J/K for the example component's capacity).
DEFAULT_CONDITIONED_FLOOR_AREA_IN_M2: float = 121.2


def default_building_sizing_context() -> SizingContext:
    """The sizing context of a default-building scenario, for tests that size one component.

    A real run gets its context from the building via ``SizingContext.for_building``, which
    reads the TABULA catalogue; a unit test that only needs one fact states that fact instead,
    so it stays fast and its numbers are visible in the test.

    Returns:
        SizingContext: a context carrying the default building's conditioned floor area.
    """
    return SizingContext(conditioned_floor_area_in_m2=DEFAULT_CONDITIONED_FLOOR_AREA_IN_M2)


def sized_example_component_config(component_id: Optional[ComponentID] = None) -> ExampleComponentConfig:
    """The default example component configuration, resolved so a component may be built from it.

    ``ExampleComponentConfig.capacity`` is a sizable field, so the preset hands back a config
    carrying ``AUTO`` and ``Component.__init__`` refuses it. Every test that constructs an
    ``ExampleComponent`` therefore resolves first, and does it through this one helper rather
    than repeating the context.

    Args:
        component_id: the identity to build the configuration for. A preset takes only an
            instance name, so an identity that carries a building is substituted afterwards;
            None means the plain ``"ExampleComponent"`` the preset builds.

    Returns:
        ExampleComponentConfig: the resolved configuration, with ``capacity`` a real number.
    """
    config = ExampleComponentConfig.preset_standard("ExampleComponent")
    if component_id is not None:
        config = dataclasses.replace(config, component_id=component_id)
    return config.resolve(default_building_sizing_context())


def round_trip_config_block(config: Any, config_class: Type, component_name: str) -> Any:
    """Sends a configuration through the record's own writer, a YAML file and the reader.

    This is line for line what ``EntryConfigurator._realize_origin``
    (:mod:`hisim.energy_system.configure`) does for an entry configured by a complete ``config``
    block: the block writer renders the configuration, the value codec turns the block back into a
    deserializer payload, the entry's key is injected as the identity the block itself never
    carries, and the class reads it. The YAML pass in the middle is what makes it a file somebody
    runs rather than a dictionary handed straight back.

    Args:
        config: The configuration to write out.
        config_class: The configuration's class, which reads the block back.
        component_name: The entry key the component is recorded under; also its identity.

    Returns:
        The configuration as its own record rebuilds it.
    """
    block = ConfigBlockWriter(PathResolver.default()).block(component_name, config)
    reloaded = yaml.safe_load(yaml.safe_dump(block))
    payload = ConfigValueCodec(config_class).to_deserializer_payload(
        reloaded, f"components.{component_name}.config", component_name
    )
    payload[ConfigBlockWriter.IDENTITY_FIELD] = {"name": component_name}
    return config_class.from_dict(payload)


class FamilyRules:
    """The setup rules of one family run alone on components, as the build runs them.

    A test that wires stand-ins by hand runs only one family, so that the rules of the other families, which may read
    what a stand-in lacks, stay out of it. A registry needs every code a rule requires, so a rule the family requires
    from another family is taken as met: a sample rule with its code that finds nothing stands in for it. For example,
    the loop-wiring rules require the fluid-loop rules, which cannot walk a hand-built loop whose channels carry no loop
    tags; the energy-port tests judge the energy ports, not the loops.
    """

    #: The family of the rules, the module of ``hisim/setup_rules/`` that holds them.
    FAMILY: ClassVar[str]

    @classmethod
    def registry(cls, rules: Optional[Sequence[Type[SetupRule]]] = None) -> SetupRuleRegistry:
        """Return a registry of the given rules, by default every rule of the family, with their other requirements taken as met.

        Args:
            rules: The rules to run; ``None`` for every rule of the family.

        Returns:
            The registry: the rules, and for every code they require that is none of them, a sample rule that finds nothing.
        """
        # The sample rules are a tool of the tests of the rules package.
        from tests.rules.sample_rules import SampleRules  # pylint: disable=import-outside-toplevel

        chosen = list(rules) if rules is not None else [rule for rule in SetupRuleRegistry.discover() if RuleCodes.family_of(rule.__module__) == cls.FAMILY]
        codes = {rule.CODE for rule in chosen}
        met = sorted({code for rule in chosen for code in rule.REQUIRES} - codes)
        return SetupRuleRegistry(chosen + [SampleRules.rule(code, f"taken-as-met-{code.lower()}") for code in met])

    @classmethod
    def refuse_a_broken_wiring(cls, components: Sequence[Any], kind: SetupKind = SetupKind.RESIDENTIAL) -> None:
        """Run the family's rules on components whose inputs are connected, as the simulator does before the first step.

        Args:
            components: The components, or stand-ins with ``component_name``, ``inputs``, ``outputs`` and ``port_sets``.
            kind: The kind the system declares.

        Raises:
            SetupRuleViolation: Listing every fault the rules found, as the family's error (for example
                ``EnergyPortWiringError``).
        """
        cls.registry().run(RuleStage.BUILD, BuiltSystem(components=tuple(components)), kind)


class EnergyPortRules(FamilyRules):
    """The energy-port setup rules (``hisim/setup_rules/energy_ports.py``) run on components; their faults raise ``EnergyPortWiringError``."""

    FAMILY: ClassVar[str] = "energy_ports"


class FluidLoopRules(FamilyRules):
    """The fluid-loop setup rules (``hisim/setup_rules/fluid_loops.py``) run on components; their faults raise ``FluidLoopWiringError``."""

    FAMILY: ClassVar[str] = "fluid_loops"


class ComponentRules(FamilyRules):
    """The component-build setup rules (``hisim/setup_rules/components.py``) run alone; their faults raise ``SetupRuleViolation``, or the cost rules' errors."""

    FAMILY: ClassVar[str] = "components"


class WiringRules(FamilyRules):
    """The wiring setup rules (``hisim/setup_rules/wiring.py``) run on a built file; their faults raise ``EnergySystemWiringError``.

    A test that drives the feed resolver or the channel matcher directly holds the refusals they recorded; :meth:`refuse`
    hands them to the rules as the wiring of a file with no wire, as the build does, so the test sees the error the build
    would raise.
    """

    FAMILY: ClassVar[str] = "wiring"

    @classmethod
    def subject(cls, wired: Any, name: str = "wiring under test") -> BuiltDocument:
        """The built file of a wired system, its model a file of this name that holds nothing else."""
        model = EnergySystemFile.model_construct(name=name, components={}, setup_kind=SetupKind.DEMO)
        return BuiltDocument(model=model, wired=wired)

    @classmethod
    def refuse(cls, refusals: Sequence[WiringRefusal]) -> None:
        """Run the wiring rules on the refusals a resolver or a matcher recorded, as the build does.

        The wired system holds no component and no wire, so that no rule of the plan judges components the test never
        meant to wire.

        Args:
            refusals: The refusals the test's resolver or matcher recorded.

        Raises:
            EnergySystemWiringError: Listing every refusal, when there is one.
        """
        wired = WiredSystem(components=(), wires=(), resolved_feeds=(), refusals=tuple(refusals))
        cls.registry().run(RuleStage.BUILD, cls.subject(wired), SetupKind.DEMO)


class DocumentRules(FamilyRules):
    """The structural setup rules (``hisim/setup_rules/document.py``) run on a document; their faults raise ``EnergySystemStructureError``."""

    FAMILY: ClassVar[str] = "document"

    @staticmethod
    def subject(text: str, rerun: Optional[bool] = None) -> LoadedDocument:
        """The document of an energy-system file written as YAML text, as the reader built it, for a run when ``rerun`` is not ``None``."""
        return LoadedDocument(model=parse_energy_system(text), document={}, rerun=rerun)

    @classmethod
    def findings(cls, text: str, rerun: Optional[bool] = None) -> StageFindings:
        """Run the structural rules alone on a document written as YAML text, and return what they found without raising."""
        subject = cls.subject(text, rerun)
        return cls.registry().findings(RuleStage.LOAD, subject, subject.model.setup_kind)


class AssemblyRules(FamilyRules):
    """The assembly setup rules (``hisim/setup_rules/assemblies.py``) run on what an expansion recorded; their faults raise ``EnergySystemImportsError``."""

    FAMILY: ClassVar[str] = "assemblies"

    @staticmethod
    def model(name: str = "imports under test") -> EnergySystemFile:
        """An energy-system file of this name, a demo, that holds nothing else: the file a subject of recorded refusals belongs to."""
        return EnergySystemFile.model_construct(name=name, components={}, imports={}, setup_kind=SetupKind.DEMO)

    @classmethod
    def findings(cls, subject: RuleSubject) -> StageFindings:
        """Run the assembly rules alone on a subject of the stage ``BUILD`` and return what they found without raising."""
        return cls.registry().findings(RuleStage.BUILD, subject, SetupKind.DEMO)


class BindingRules(FamilyRules):
    """The binding setup rules (``hisim/setup_rules/bindings.py``) run on a file written as YAML text; their faults raise ``EnergySystemClassBindingError``.

    The bound file is bound by the real binder and the configured file configured by the real configurator, so a test
    writes the entries that break a rule and sees what a run of the file would see.
    """

    FAMILY: ClassVar[str] = "bindings"

    @staticmethod
    def file(entries: str) -> EnergySystemFile:
        """The file of a ``demo`` system whose ``components`` block holds the given entries, indented by two spaces."""
        text = f"schema_version: 3\nname: binding rule under test\nsetup_kind: demo\ncomponents:\n{entries}"
        return EnergySystemReader.build(RawDocument.parse_text(text, "inline"), "inline")

    @classmethod
    def bound(cls, entries: str) -> BoundDocument:
        """The bound file of the given entries, as ``validate_classes`` hands it to the rules."""
        model = cls.file(entries)
        return BoundDocument(model=model, bindings=ClassBinder(model).bind())

    @classmethod
    def configured(cls, entries: str, resolver: Optional[PathResolver] = None) -> ConfiguredDocument:
        """The configured file of the given entries, as ``configure_energy_system`` hands it to the rules; the entries must bind."""
        model = cls.file(entries)
        outcome = ConfigurationOutcome.attempt(model, ClassBinder(model).bind(), resolver or PathResolver.default())
        return ConfiguredDocument(model=model, outcome=outcome)

    @classmethod
    def findings(cls, subject: Any, rules: Optional[Sequence[Type[SetupRule]]] = None) -> StageFindings:
        """Run the family's rules, or the rules given, on a subject and return what they found without raising."""
        return cls.registry(rules).findings(RuleStage.BUILD, subject, SetupKind.DEMO)


class SizingRules(BindingRules):
    """The sizing setup rules (``hisim/setup_rules/sizing.py``) run on a configured file; their faults raise ``EnergySystemSizingError``."""

    FAMILY: ClassVar[str] = "sizing"


class AfterRunRules:
    """The setup rules after the run on an energy balance built by hand, as the post-processing runs them.

    A test of the balance builds an :class:`~hisim.postprocessing.energy_balance.EnergyBalanceReport` from a hand-made
    result table and stand-ins; these helpers hand it to the rules as the run's balance, beside an empty result table
    with no outputs and no steps, which the rules of the table (``AR-01``, ``AR-02``) pass. So the rules judge exactly the balance the test
    built, and a port the test fills with NaN reaches the port rule ``AR-03``, as it did when the balance judged itself.
    """

    @staticmethod
    def subject(balance: EnergyBalanceReport) -> RunResults:
        """The results of a run whose energy balance is ``balance``."""
        return RunResults(results=pd.DataFrame(), outputs=(), components=(), timesteps=0, read_energy_balance=lambda: balance)

    @classmethod
    def refuse(cls, balance: EnergyBalanceReport, kind: SetupKind = SetupKind.RESIDENTIAL) -> None:
        """Run every rule after the run on ``balance``, as the post-processing does first thing.

        Raises:
            EnergyBalanceError: Listing every fault of the balance's rules.
        """
        SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, cls.subject(balance), kind)

    @staticmethod
    def post_processing(result_directory: str, export: bool, kind: SetupKind = SetupKind.RESIDENTIAL) -> Any:
        """The part of a post-processing transfer the judging reads: options with or without ``EXPORT_ENERGY_BALANCE``, a directory, a kind."""
        return SimpleNamespace(
            post_processing_options=[PostProcessingOptions.EXPORT_ENERGY_BALANCE] if export else [],
            simulation_parameters=SimpleNamespace(result_directory=result_directory, seconds_per_timestep=900),
            setup_kind=kind,
        )


class SetupTestParameters:
    """Simulation parameters for a system-setup test, with the KPI machinery switched on.

    ``SimulationParameters.one_day_only`` enables no post-processing at all, and every setup test
    in this suite used it as-is. A setup could therefore run every timestep, write finished.flag,
    satisfy its test, and still fail the instant anyone asked it for KPIs -- which is precisely
    what four of them did, each discovered only when something else went looking. The failures
    lived entirely in post-processing and nothing in the tests reached it.

    Building the parameters here rather than in each test means a new setup test exercises that
    path by default instead of by remembering to.
    """

    OPTIONS: ClassVar[Tuple[PostProcessingOptions, ...]] = (
        PostProcessingOptions.COMPUTE_KPIS,
        PostProcessingOptions.WRITE_KPIS_TO_JSON,
        PostProcessingOptions.COMPUTE_CAPEX,
        PostProcessingOptions.COMPUTE_OPEX,
    )

    @classmethod
    def one_day_with_kpis(cls, year: int = 2021, seconds_per_timestep: int = 60) -> SimulationParameters:
        """Return one-day parameters that compute KPIs and costs.

        Args:
            year: the simulation year.
            seconds_per_timestep: the resolution.

        Returns:
            SimulationParameters: one day, with the KPI and cost options enabled.
        """
        parameters = SimulationParameters.one_day_only(year=year, seconds_per_timestep=seconds_per_timestep)
        parameters.post_processing_options.extend(cls.OPTIONS)
        return parameters


def get_number_of_outputs(list_of_components: list) -> int:
    """Calculates the number of outputs for a list of components or individual outputs.

    Iterates over the list and, for each entry, either counts it as a single
    output (if it is a ``ComponentOutput`` instance) or sums the length of the
    component's ``.outputs`` collection.

    Args:
        list_of_components (list): Mixed list of component instances (which
            expose an ``.outputs`` attribute) and individual ``ComponentOutput``
            objects.

    Returns:
        int: Total number of outputs across all entries in the list.
    """
    number_of_outputs = 0
    for component in list_of_components:
        if isinstance(component, ComponentOutput):
            number_of_outputs = number_of_outputs + 1
        else:
            number_of_outputs = number_of_outputs + len(component.outputs)
    return number_of_outputs


def add_global_index_of_real_components(
    list_of_components: list, number_of_fake_inputs: int
) -> None:
    """Sets the global index for real component outputs.

    Iterates over each component in the list and assigns a global_index to every output it declared, in the order of
    its ``.outputs`` collection, as the simulator registers them. This includes outputs a component declared through a
    helper part it composes (such as :class:`hisim.part_load.PartLoadControl`), which no attribute of the component
    holds.

    The indices start after the offset provided by number_of_fake_inputs,
    ensuring fake-component indices come first in the global ordering.

    Args:
        list_of_components (list): List of component instances, each with its ``.outputs`` collection.
        number_of_fake_inputs (int): Offset to apply so fake-component indices
            come first in the global index sequence.

    Returns:
        None: Mutates the global_index attribute on each ComponentOutput.
    """
    counter = 0 + number_of_fake_inputs
    for component in list_of_components:
        for output in component.outputs:
            output.global_index = counter
            counter = counter + 1


def add_global_index_of_fake_components(list_of_components: list) -> int:
    """Sets global index for fake components (individual ComponentOutput objects).

    Assigns sequential global_index values starting from 0 to each ComponentOutput
    in the list. These "fake components" are individual ComponentOutput objects
    rather than full component instances.

    Args:
        list_of_components (list): List of ComponentOutput instances (referred to
            as "fake components" in this context).

    Returns:
        int: Count of fake components (used as offset by callers to ensure
            non-overlapping indices with real components).
    """
    number_of_fake_inputs = len(list_of_components)
    counter = 0
    for component in list_of_components:
        component.global_index = counter
        counter = counter + 1
    return number_of_fake_inputs


def add_global_index_of_components(list_of_components: list) -> None:
    """Adds the global index of components.

    Partitions the mixed list into real components (full component instances) and
    fake components (individual ComponentOutput objects). Assigns non-overlapping
    global indices starting with fake components (indices 0 to n-1), followed by
    real component outputs (indices n onwards).

    Args:
        list_of_components (list): Mixed list of component instances and
            ComponentOutput objects.

    Returns:
        None: Mutates the global_index attribute on each ComponentOutput.
    """
    list_of_real_components = []
    list_of_fake_components = []
    for component in list_of_components:
        if isinstance(component, ComponentOutput):
            list_of_fake_components.append(component)
        else:
            list_of_real_components.append(component)
    number_of_fake_inputs = add_global_index_of_fake_components(list_of_fake_components)
    add_global_index_of_real_components(
        list_of_components=list_of_real_components,
        number_of_fake_inputs=number_of_fake_inputs,
    )


def prepare_components(*components: Any) -> PreparedSeriesStore:
    """Runs the preparation phase for components built outside a simulator and hands each of them the store.

    A test that calls ``i_prepare_simulation()`` on a bare component calls this first, because the component looks its
    series up in the calculation's prepared series (``roadmap/preparation_phase_spec.md`` §5); the simulator does the
    same for the components it adds. The phase runs with the first component's simulation parameters.

    Example::

        occupancy = LpgHousehold(config=config, my_simulation_parameters=parameters)
        prepare_components(occupancy)
        occupancy.i_prepare_simulation()

    Args:
        components: the components, in the order whose LPG households are numbered.

    Returns:
        PreparedSeriesStore: the store the components were handed.
    """
    store = PreparedSeriesStore()
    PreparationPhase.run([component.config for component in components], components[0].my_simulation_parameters, store)
    for component in components:
        component.set_prepared_series(store)
    return store


def prepare_together(repository: SimRepository, *components: Any) -> None:
    """Prepares components built outside a simulator as the simulator does: the repository, the series, their own preparation.

    Example: ``prepare_together(SimRepository(), weather, pv_system)`` runs the weather's step and the array's, which
    reads it, and then both components' ``i_prepare_simulation``.

    Args:
        repository: the repository all of them share.
        components: the components of one calculation, in the order the simulator would prepare them.
    """
    for component in components:
        component.set_sim_repo(repository)
    prepare_components(*components)
    for component in components:
        component.i_prepare_simulation()


def prepare_alone(component: Any, repository: SimRepository) -> None:
    """Prepares one component that reads no other's series, a weather or an occupancy, by :func:`prepare_together`.

    Args:
        component: the component.
        repository: the repository it publishes to.
    """
    prepare_together(repository, component)


def synthetic_weather_year(rows: int, seconds_per_timestep: int = 3600, first_irradiance: float = 100.0) -> WeatherYearSeries:
    """Return a prepared weather from 1 January 2021 whose sun stands in the south at 45° and whose other series rise by one per row.

    Args:
        rows: the number of timesteps.
        seconds_per_timestep: the length of one.
        first_irradiance: the first value of the rising series, the irradiances and the temperature among them.

    Returns:
        WeatherYearSeries: the series.
    """
    constant = {"azimuth_in_degrees": 180.0, "apparent_zenith_in_degrees": 45.0, "direct_normal_irradiance_extra_in_watt_per_square_meter": 1400.0}
    arrays = {
        name: np.full(rows, constant[name]) if name in constant else first_irradiance + np.arange(float(rows))
        for name in WeatherYearSeries.COLUMN_PER_SERIES
    }
    labels = pd.date_range("2021-01-01", periods=rows, freq=f"{seconds_per_timestep}s")
    return WeatherYearSeries(source="a synthetic sky", standard_time_labels=labels, **arrays)


def weather_cache_entry(config: WeatherConfig, parameters: SimulationParameters) -> CacheEntry:
    """Return the cache entry a run's weather step looks its series up in, for a test that files a small frame there.

    Args:
        config: the weather configuration.
        parameters: the run's parameters, which name the cache directory.

    Returns:
        CacheEntry: where the entry is or will be, and whether it is there.
    """
    [step] = PreparationStep.steps_of(type(config))
    [request] = step.requests_of(UnsizedConfigView(config, step.kind), parameters, {})
    return CacheClient.from_environment().lookup_producer(step.cache_key_of(request), parameters.cache_locations())


class LocalLpgStandIn:
    """Answers every household the local LoadProfileGenerator would compute with a constant profile of a stated yearly sum.

    A test of a setup or a file in ``USE_COMPUTED_PROFILE`` mode installs it so the preparation phase stays fast, offline and
    writes no cache entry: the profile store's ``results_of`` is replaced, so neither the cache nor the generator is
    asked. The profile covers 366 days from 1 January 00:00 on the wall clock, as the generator's profile of a year does,
    so the yearly electricity fact of a common year is the stated sum. It reports the two cars of the set ``Bus and two
    30 km/h Cars`` (:attr:`CARS`), which stay at home, so every recorded file that names a car finds it.

    Example: ``seen = LocalLpgStandIn.install(monkeypatch, 4_658.0)`` makes the CHR01 occupancy of 2021 contribute
    4,658 kWh/a, and ``seen`` lists the calcspecs the phase asked for.
    """

    #: The minutes of a common year, over which the stated yearly sum is spread.
    MINUTES_PER_COMMON_YEAR: ClassVar[int] = 365 * 24 * 60
    #: The minutes of the profile: a year and the first day of the next, as the generator delivers.
    MINUTES_OF_THE_PROFILE: ClassVar[int] = 366 * 24 * 60
    #: The cars' names, as the LoadProfileGenerator writes them.
    CARS: ClassVar[Tuple[str, ...]] = ("Car 1, 22kW Charging Power, avg. Speed 30 km/h", "Car 2, 22kW Charging Power, avg. Speed 30 km/h")

    @classmethod
    def install(cls, monkeypatch: Any, consumption_in_kwh_per_year: float) -> List[LpgCalcSpec]:
        """Replace the profile store's lookup and return the list that collects every calcspec asked for.

        Args:
            monkeypatch: pytest's monkeypatch fixture.
            consumption_in_kwh_per_year: the yearly electricity of every household, in kWh.

        Returns:
            List[LpgCalcSpec]: filled as the phase asks for profiles.
        """
        seen: List[LpgCalcSpec] = []
        profile = cls.profile_of(consumption_in_kwh_per_year)

        def results_of(store: LpgProfileStore, calcspecs: Sequence[LpgCalcSpec]) -> List[LpgHouseholdResult]:
            del store
            seen.extend(calcspecs)
            return [profile for _calcspec in calcspecs]

        monkeypatch.setattr(LpgProfileStore, "results_of", results_of)
        return seen

    @classmethod
    def install_generator(cls, monkeypatch: Any, consumption_in_kwh_per_year: float) -> List[LpgCalcSpec]:
        """Replace only the generator behind the profile store, which then files the profiles in the cache as for real.

        Example: ``computed = LocalLpgStandIn.install_generator(monkeypatch, 4_658.0)`` before two preparations of one
        file on an empty cache leaves ``computed`` with the household's calcspec once: the second reads the cache.

        Args:
            monkeypatch: pytest's monkeypatch fixture.
            consumption_in_kwh_per_year: the yearly electricity of every household, in kWh.

        Returns:
            List[LpgCalcSpec]: filled with every calcspec the generator is asked to compute.
        """
        computed: List[LpgCalcSpec] = []
        profile = cls.profile_of(consumption_in_kwh_per_year)

        def computed_profiles_of(store: LpgProfileStore, calcspecs: Sequence[LpgCalcSpec], cache_directory: str) -> List[LpgHouseholdResult]:
            del store, cache_directory
            computed.extend(calcspecs)
            return [profile for _calcspec in calcspecs]

        monkeypatch.setattr(LpgProfileStore, "computed_profiles_of", computed_profiles_of)
        return computed

    @classmethod
    def profile_of(cls, consumption_in_kwh_per_year: float) -> LpgHouseholdResult:
        """Return the stand-in's constant profile of a stated yearly electricity, in kWh.

        Example: ``profile_of(525.6).electricity_per_minute_in_kwh[0]`` is 0.001.
        """
        minutes = cls.MINUTES_OF_THE_PROFILE
        return LpgHouseholdResult(
            start_time="2021-01-01T00:00:00",
            persons_at_high_activity=[1.0] * minutes,
            persons_at_low_activity=[0.0] * minutes,
            electricity_per_minute_in_kwh=[consumption_in_kwh_per_year / cls.MINUTES_PER_COMMON_YEAR] * minutes,
            electricity_without_flexible_appliances_per_minute_in_kwh=[0.0] * minutes,
            warm_water_per_minute_in_liter=[0.0] * minutes,
            inner_device_heat_gains_per_minute_in_kwh=[0.0] * minutes,
            cars=[
                LpgCarRecord(
                    car_name=car_name,
                    household_name="CHR01 Couple both at Work",
                    location_code_per_minute=[1] * minutes,
                    driven_distance_per_minute_in_meter=[0.0] * minutes,
                )
                for car_name in cls.CARS
            ],
            flexibility_events=[],
        )

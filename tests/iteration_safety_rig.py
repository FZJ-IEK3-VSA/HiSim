"""Component discovery, twin caching and isolated input stepping for iteration-safety checks.

Discovers every unique component class reachable from ``energy_systems/*.energy_system.yaml`` via a minimal
greedy set cover of the recorded twins, caches the configured and prepared twins once per step length, and
constructs fresh isolated component instances wired onto deterministic fake outputs that preserve shared-source
wiring topology.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime
import random
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Sequence, Set, Tuple, Type

from hisim import component as cp, loadtypes as lt
from hisim.calculation_scope import CalculationScope
from hisim.components.air_conditioner import AirConditioner
from hisim.components.controller_l1_electrolyzer_h2 import ElectrolyzerController
from hisim.components.generic_electrolyzer_h2 import Electrolyzer
from hisim.components.lpg_household import LpgDataAcquisitionMode, LpgHouseholdConfig
from hisim.components.more_advanced_heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.config import concrete
from hisim.dynamic_component import DynamicComponent
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.classes import validate_classes
from hisim.energy_system.document import RawDocument
from hisim.energy_system.executor import BuiltEnergySystem, EnergySystemExecutor
from hisim.energy_system.groups import expand_groups
from hisim.energy_system.loader import EnergySystemReader
from hisim.energy_system.source_lines import LineIndex
from hisim.energy_system.wiring import wire_energy_system
from hisim.lpg.household_result import LpgCarRecord, LpgHouseholdResult
from hisim.preparation.store import PreparedSeriesStore
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from tests import functions_for_testing as fft


@dataclasses.dataclass(frozen=True)
class TwinComponentSpec:
    """One unique component class discovered in the recorded twins and a twin that instantiates it.

    Attributes:
        component_class: The concrete component class.
        twin_filename: Basename of the recorded ``*.energy_system.yaml`` chosen to build it.
        component_name: Instance name of the component inside that twin.
    """

    component_class: Type[cp.Component]
    twin_filename: str
    component_name: str


class InputSampler:
    """Draws deterministic, physically plausible input vectors for an isolated component's input groups."""

    #: Default continuous sampling ranges by unit, ``(low, high)`` in that unit.
    UNIT_RANGES: ClassVar[Mapping[lt.Units, Tuple[float, float]]] = {
        lt.Units.FRACTION: (0.0, 1.0),
        lt.Units.KELVIN: (2.0, 20.0),
        lt.Units.KG_PER_SEC: (0.0, 0.5),
        lt.Units.LITER: (0.0, 5.0),
        lt.Units.WATT: (0.0, 5000.0),
        lt.Units.KILOWATT: (0.0, 500.0),
        lt.Units.WATT_HOUR: (0.0, 2000.0),
        lt.Units.WATT_PER_SQUARE_METER: (0.0, 800.0),
        lt.Units.DEGREES: (10.0, 180.0),
        lt.Units.METER: (0.0, 1000.0),
        lt.Units.PASCAL: (98000.0, 103000.0),
    }
    #: Values of the inputs whose name and unit do not tell their range, by component class and input. For example, the
    #: heat pump's hot-water switch is 0 or 2; with 0 or 1 it would never charge the hot-water tank.
    SIGNALS: ClassVar[Mapping[Tuple[Type[cp.Component], str], Tuple[float, ...]]] = {
        (MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLib.OnOffSwitchSH): (-1.0, 0.0, 1.0),
        (MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW): (0.0, 2.0),
        (ElectrolyzerController, ElectrolyzerController.ProvidedLoadInWatt): (0.0, 1.0e5, 4.0e5, 9.0e5),
    }
    #: Units of quantities that are often exactly 0: a parked car, a pump that stands, an hour without sun.
    UNITS_OFTEN_ZERO: ClassVar[frozenset[lt.Units]] = frozenset(
        {lt.Units.WATT, lt.Units.KG_PER_SEC, lt.Units.LITER, lt.Units.METER, lt.Units.WATT_PER_SQUARE_METER}
    )
    #: The share of the samples in these units that are 0.
    SHARE_OF_ZEROS: ClassVar[float] = 0.25

    @classmethod
    def sample_channel(cls, component: cp.Component, channel: cp.ComponentInput, rng: random.Random) -> float:
        """Return one plausible deterministic input value for ``channel`` on ``component``.

        Args:
            component: The component that owns ``channel``.
            channel: The input channel to sample a value for.
            rng: Seeded random generator.

        Returns:
            One value in ``channel``'s physical unit and valid operating domain.
        """
        field_lower = channel.field_name.lower()
        unit = channel.unit
        signals = cls.SIGNALS.get((type(component), channel.field_name))
        if signals is not None:
            sampled = rng.choice(signals)
        elif (
            unit in cls.UNITS_OFTEN_ZERO
            and not any(token in field_lower for token in ("fullload", "minimum", "maximum"))
            and rng.random() < cls.SHARE_OF_ZEROS
        ):
            sampled = 0.0
        elif isinstance(component, AirConditioner) and channel.field_name == AirConditioner.ModulatingPowerSignal:
            # Stay at 0 or within the compressor's valid modulation band for cooling or heating.
            mode = rng.choice((-1, 0, 1)) if component.config.heating_points else rng.choice((-1, 0))
            if mode == 0:
                sampled = 0.0
            elif mode < 0:
                sampled = rng.uniform(-1.0, -concrete(component.config.minimum_cooling_power_share))
            else:
                sampled = rng.uniform(concrete(component.config.minimum_heating_power_share), 1.0)
        elif isinstance(component, Electrolyzer) and channel.field_name == Electrolyzer.LoadInput:
            # Stay above the polarization curve's lower interpolation bound (~45 kW) when active.
            sampled = rng.uniform(210.0, 950.0)
        elif unit == lt.Units.BINARY:
            sampled = float(rng.choice([0, 1]))
        elif unit == lt.Units.PERCENT:
            sampled = rng.uniform(20.0, 95.0) if "humidity" in field_lower else rng.uniform(0.0, 1.0)
        elif unit == lt.Units.CELSIUS:
            if "average" in field_lower:
                sampled = rng.uniform(-5.0, 18.0)
            elif any(token in field_lower for token in ("outside", "ambient", "primary")):
                sampled = rng.uniform(-5.0, 25.0)
            elif any(
                token in field_lower
                for token in ("residence", "indoorair", "setheatingtemperatureincelsius", "setcoolingtemperatureincelsius")
            ):
                sampled = rng.uniform(18.0, 26.0)
            elif "modifier" in field_lower:
                sampled = rng.uniform(0.0, 10.0)
            else:
                sampled = rng.uniform(15.0, 70.0)
        elif unit == lt.Units.WATT:
            if any(token in field_lower for token in ("minimumcharging", "maximumcharging", "minimumdischarging", "maximumdischarging")):
                sampled = rng.uniform(500.0, 5000.0)
            elif any(token in field_lower for token in ("toorfrom", "grid", "surplus", "loadingpower")):
                sampled = rng.uniform(-3000.0, 5000.0)
            else:
                sampled = rng.uniform(0.0, 5000.0)
        elif unit in cls.UNIT_RANGES:
            low, high = cls.UNIT_RANGES[unit]
            sampled = rng.uniform(low, high)
        elif unit == lt.Units.ANY:
            sampled = cls._sample_any_unit(field_lower, rng)
        else:
            sampled = rng.uniform(0.0, 10.0)
        return sampled

    @staticmethod
    def _sample_any_unit(field_lower: str, rng: random.Random) -> float:
        """Sample a plausible value for an input channel declared with ``Units.ANY``."""
        if "operatingmode" in field_lower or "location" in field_lower:
            sampled = float(rng.choice([0, 1, 2]))
        elif any(token in field_lower for token in ("heatingmode", "season", "mode", "state", "signal")):
            sampled = float(rng.choice([0, 1]))
        elif "temperature" in field_lower:
            sampled = rng.uniform(20.0, 60.0)
        elif any(token in field_lower for token in ("power", "load", "demand")):
            sampled = rng.uniform(0.0, 4000.0)
        else:
            sampled = float(rng.choice([0.0, 1.0]))
        return sampled

    @classmethod
    def sample_vector(
        cls,
        component: cp.Component,
        groups: Sequence[Tuple[cp.ComponentInput, cp.ComponentOutput]],
        rng: random.Random,
    ) -> List[float]:
        """Sample a coherent input vector for ``groups`` respecting physical pair bounds.

        Enforces ``min <= max`` on battery charging/discharging and heat-pump load limits, ``unraised <= raised`` on
        heat-pump supply set-point pairs, and ``RequestedPartLoadRatioDhw + RequestedPartLoadRatioSh <= 1`` for
        dual-circuit generators.

        Args:
            component: The component under test.
            groups: Grouped ``(representative_input, fake_output)`` pairs.
            rng: Seeded random generator.

        Returns:
            One float value per group in ``groups`` order.
        """
        values = [cls.sample_channel(component, channel, rng) for channel, _ in groups]
        by_lower = {channel.field_name.lower(): index for index, (channel, _) in enumerate(groups)}
        for name, low_index in by_lower.items():
            for low_token, high_token in (
                ("minimumcharging", "maximumcharging"),
                ("minimumdischarging", "maximumdischarging"),
                ("minimumload", "fullload"),
            ):
                if low_token in name:
                    high_name = name.replace(low_token, high_token)
                    if high_name in by_lower and values[low_index] > values[by_lower[high_name]]:
                        high_index = by_lower[high_name]
                        values[low_index], values[high_index] = values[high_index], values[low_index]
        by_name = {channel.field_name: index for index, (channel, _) in enumerate(groups)}
        for low_name, high_name in (
            ("SupplyTemperatureSetWithoutRaiseInCelsius", "SupplyTemperatureSetForDHWInCelsius"),
            ("SetHeatingTemperatureWithoutRaiseInCelsius", "SetHeatingTemperatureSH"),
        ):
            if low_name in by_name and high_name in by_name:
                low_index, high_index = by_name[low_name], by_name[high_name]
                if values[low_index] > values[high_index]:
                    values[low_index], values[high_index] = values[high_index], values[low_index]
        if "RequestedPartLoadRatioDhw" in by_name and "RequestedPartLoadRatioSh" in by_name:
            dhw_index, sh_index = by_name["RequestedPartLoadRatioDhw"], by_name["RequestedPartLoadRatioSh"]
            combined = values[dhw_index] + values[sh_index]
            if combined > 1.0:
                values[dhw_index] /= combined
                values[sh_index] /= combined
            if "IsModulating" in by_name and values[by_name["IsModulating"]] == 1.0 and (
                values[by_name["OperatingMode"]] == lt.HeatingMode.DOMESTIC_HOT_WATER.value
            ):
                # A modulating burner may stretch the hot-water charge over the whole step, so no time is left to heat rooms.
                values[sh_index] = 0.0
        return values


class IsolatedComponent:
    """One prepared component wired onto dedicated fake outputs that preserve its real shared-source topology."""

    def __init__(self, component: cp.Component) -> None:
        """Clone each connected source output into a component-local fake output and allocate its value vector.

        Inputs that share the same ``(source_component_name, source_field_name)`` in the recorded twin share one
        fake output here so physical equalities (such as an air-source heat pump reading the same outdoor air on
        three channels) are preserved.

        Args:
            component: A prepared and wired component instance.
        """
        self.component = component
        fakes_by_source: Dict[Tuple[str, str], cp.ComponentOutput] = {}
        self.groups: List[Tuple[cp.ComponentInput, cp.ComponentOutput]] = []
        fakes: List[cp.ComponentOutput] = []
        for channel in component.inputs:
            if channel.source_output is None:
                continue
            source = channel.source_output
            source_key = (source.component_name, source.field_name)
            if source_key not in fakes_by_source:
                fake = cp.ComponentOutput(
                    source.component_name,
                    source.field_name,
                    source.load_type,
                    source.unit,
                    postprocessing_flag=source.postprocessing_flag,
                    energy_port=source.energy_port,
                    output_description=source.output_description,
                    source_component_class=source.source_component_class,
                    component_id=source.component_id,
                    display_config=source.display_config,
                    may_be_non_finite=source.may_be_non_finite,
                    aggregation=source.aggregation,
                    fluid_loop=source.fluid_loop,
                    statistic=source.statistic,
                )
                fakes_by_source[source_key] = fake
                fakes.append(fake)
                self.groups.append((channel, fake))
            channel.source_output = fakes_by_source[source_key]
        fft.add_global_index_of_components([*fakes, component])
        self.stsv = cp.SingleTimeStepValues(len(fakes) + len(component.outputs))

    def write_inputs(self, values: Sequence[float]) -> None:
        """Write ``values`` into the fake outputs feeding this component's inputs."""
        for (_, fake), value in zip(self.groups, values, strict=True):
            self.stsv.set_output_value(fake, value)

    def read_outputs(self) -> Dict[str, float]:
        """Return every output value currently in ``self.stsv``, keyed by output field name."""
        return {output.field_name: float(self.stsv.values[output.global_index]) for output in self.component.outputs}

    def simulate(self, values: Sequence[float], timestep: int, *, force_convergence: bool = False) -> Dict[str, float]:
        """Write ``values``, call ``i_simulate`` and return all output values by field name."""
        self.write_inputs(values)
        self.component.i_simulate(timestep, self.stsv, force_convergence)
        return self.read_outputs()


class TwinComponentCatalog:
    """Discovers every unique component class of the recorded energy systems and of :attr:`TEST_SYSTEMS`."""

    #: Directory holding all recorded energy systems (flat and composed).
    ENERGY_SYSTEMS_DIR: ClassVar[Path] = Path(__file__).resolve().parents[1] / "energy_systems"
    #: The tests' own systems whose components no recorded energy system names: the idealized heater and its controller.
    TEST_SYSTEMS: ClassVar[Tuple[Path, ...]] = (
        Path(__file__).resolve().parent / "energy_systems" / "idealized_electric_heater.energy_system.yaml",
    )
    #: Simulation start date covering winter heating, PV daylight and synthetic car driving at 10:00.
    START_DATE: ClassVar[datetime.datetime] = datetime.datetime(2021, 1, 1)
    #: Cars present in the twins that use computed LPG households with car driving.
    SYNTHETIC_CAR_NAMES: ClassVar[Tuple[str, ...]] = (
        "Car 1, 22kW Charging Power, avg. Speed 30 km/h",
        "Car 2, 22kW Charging Power, avg. Speed 30 km/h",
    )

    @classmethod
    def paths(cls) -> Dict[str, Path]:
        """Return the energy systems the components are taken from, by file name."""
        return {path.name: path for path in (*sorted(cls.ENERGY_SYSTEMS_DIR.glob("*.energy_system.yaml")), *cls.TEST_SYSTEMS)}

    @classmethod
    def discover(cls) -> Tuple[TwinComponentSpec, ...]:
        """Return one :class:`TwinComponentSpec` per unique component class of the systems in :meth:`paths`.

        Uses a greedy set cover over the systems so the smallest number of twins supplies real configurations
        for every reachable component class.

        Returns:
            Tuple of specs sorted by component class name.
        """
        file_classes: Dict[str, Dict[Type[cp.Component], str]] = {}
        all_classes: Set[Type[cp.Component]] = set()
        for path in cls.paths().values():
            model = EnergySystemReader.read(path)
            expanded_imports, imports = expand_imports(model)
            expanded, _ = expand_groups(expanded_imports)
            bindings = validate_classes(expanded, file=str(path), source_map=imports.source_map)
            class_map: Dict[Type[cp.Component], str] = {}
            for binding in bindings:
                class_map.setdefault(binding.component_class, binding.name)
            file_classes[path.name] = class_map
            all_classes.update(class_map)

        uncovered = set(all_classes)
        chosen: Dict[Type[cp.Component], TwinComponentSpec] = {}
        while uncovered:
            best_name, best_map = max(
                file_classes.items(),
                key=lambda item: (len(uncovered & set(item[1])), -len(item[1]), item[0]),
            )
            for component_class in uncovered & set(best_map):
                chosen[component_class] = TwinComponentSpec(
                    component_class=component_class,
                    twin_filename=best_name,
                    component_name=best_map[component_class],
                )
            uncovered -= set(best_map)
        return tuple(sorted(chosen.values(), key=lambda spec: spec.component_class.__name__))

    @classmethod
    def synthetic_lpg_result(cls) -> LpgHouseholdResult:
        """Return a deterministic 3-day synthetic household result with cars so car twins need no pylpg service."""
        minutes = 3 * 24 * 60
        drive_minute = 10 * 60
        zeros = [0.0] * minutes
        cars = [
            LpgCarRecord(
                car_name=car_name,
                household_name="CHR01 Couple both at Work HH1",
                location_code_per_minute=[1] * drive_minute + [0] + [2] * (minutes - drive_minute - 1),
                driven_distance_per_minute_in_meter=[1500.0 if minute == drive_minute else 0.0 for minute in range(minutes)],
            )
            for car_name in cls.SYNTHETIC_CAR_NAMES
        ]
        return LpgHouseholdResult(
            start_time="2021-01-01T00:00:00",
            persons_at_high_activity=zeros,
            persons_at_low_activity=zeros,
            electricity_per_minute_in_kwh=[0.005] * minutes,
            electricity_without_flexible_appliances_per_minute_in_kwh=zeros,
            warm_water_per_minute_in_liter=[0.02] * minutes,
            inner_device_heat_gains_per_minute_in_kwh=[0.001] * minutes,
            cars=cars,
            flexibility_events=[],
        )


class TwinRigFactory:
    """Caches configured covering twins per step length and mints fresh isolated component instances cheaply."""

    def __init__(self, work_dir: Path) -> None:
        """Initialize an empty twin cache and dynamic-component clone pool under ``work_dir``."""
        self.work_dir = work_dir
        self._built: Dict[
            Tuple[str, int],
            Tuple[
                BuiltEnergySystem,
                Any,
                SimulationParameters,
                PreparedSeriesStore,
                Dict[str, Any],
                Dict[str, Dict[str, cp.ComponentOutput]],
            ],
        ] = {}
        self._shared_results: Dict[int, Dict[str, Any]] = {}
        #: Per ``(twin_filename, seconds_per_timestep, component_name)`` queue of untouched wired DynamicComponent clones.
        self._pool: Dict[Tuple[str, int, str], List[cp.Component]] = {}

    def _prepare_twin(
        self, twin_filename: str, seconds_per_timestep: int
    ) -> Tuple[
        BuiltEnergySystem,
        Any,
        SimulationParameters,
        PreparedSeriesStore,
        Dict[str, Any],
        Dict[str, Dict[str, cp.ComponentOutput]],
    ]:
        """Configure and prepare ``twin_filename`` once at ``seconds_per_timestep`` and cache configs and wiring."""
        cache_key = (twin_filename, seconds_per_timestep)
        if cache_key in self._built:
            return self._built[cache_key]

        source = TwinComponentCatalog.paths()[twin_filename]
        target = self.work_dir / f"{seconds_per_timestep}_{twin_filename}"
        text = source.read_text(encoding="utf-8")
        has_car_driving = "CarDriving" in text
        if not has_car_driving:
            text = text.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE")
        target.write_text(text, encoding="utf-8")

        parameters = SimulationParameters(
            TwinComponentCatalog.START_DATE,
            TwinComponentCatalog.START_DATE + datetime.timedelta(days=1),
            seconds_per_timestep,
        )
        parameters.result_directory = str(self.work_dir / f"{source.stem}_{seconds_per_timestep}_results")

        with CalculationScope.open(label=str(target), run_directory=parameters.result_directory):
            document, origin = RawDocument.read(target)
            model = EnergySystemReader.build(document, origin)
            source_lines = LineIndex.from_text(text, target.name) if model.needs_expansion() else None
            executor = EnergySystemExecutor(
                model=model,
                simulation_parameters=parameters,
                source_directory=str(target.parent.resolve()),
                source_filename=target.stem,
                source_energy_system=str(target),
                source_lines=source_lines,
                document=document,
            )
            expanded_model, _, _ = executor.expand()
            for digest, result in self._shared_results.get(seconds_per_timestep, {}).items():
                executor.prepared_series.file(digest, result)
            if has_car_driving:
                self._prefile_synthetic_lpg(executor, parameters)
            built = executor.build()
            self._shared_results.setdefault(seconds_per_timestep, {}).update(
                executor.prepared_series._results  # pylint: disable=protected-access  # share read-only prepared series across twins at same dt
            )
            built.simulator.connect_all_components()
            configs_by_name = dict(built.configured.configs)
            wiring_by_name: Dict[str, Dict[str, cp.ComponentOutput]] = {}
            for wrapped in built.simulator.wrapped_components:
                comp = wrapped.my_component
                wiring_by_name[comp.component_name] = {
                    channel.field_name: channel.source_output
                    for channel in comp.inputs
                    if channel.source_output is not None
                }
                if isinstance(comp, DynamicComponent):
                    self._pool.setdefault((twin_filename, seconds_per_timestep, comp.component_name), []).append(comp)
        entry = (built, expanded_model, parameters, executor.prepared_series, configs_by_name, wiring_by_name)
        self._built[cache_key] = entry
        return entry

    def _mint_dynamic_clone(self, twin_filename: str, seconds_per_timestep: int) -> None:
        """Instantiate and wire one fresh twin copy and push its dynamic components into the clone pool."""
        built, expanded_model, parameters, prepared_series, _, _ = self._prepare_twin(twin_filename, seconds_per_timestep)
        with CalculationScope.open(label=built.source_energy_system, run_directory=parameters.result_directory):
            wired = wire_energy_system(
                expanded_model,
                built.configured,
                parameters,
                consuming=built.imports.consuming,
                selection=built.imports.selection if built.imports.selection else None,
            )
            wired.apply(built.model.name)
            simulator = Simulator(
                module_directory=str(self.work_dir),
                module_filename=built.model.name,
                my_simulation_parameters=parameters,
                prepared_series=prepared_series,
            )
            for _name, component in wired.components:
                simulator.add_component(component, connect_automatically=False)
            simulator.connect_all_components()
            for wrapped in simulator.wrapped_components:
                if isinstance(wrapped.my_component, DynamicComponent):
                    self._pool.setdefault(
                        (twin_filename, seconds_per_timestep, wrapped.my_component.component_name), []
                    ).append(wrapped.my_component)

    @staticmethod
    def _prefile_synthetic_lpg(executor: EnergySystemExecutor, parameters: SimulationParameters) -> None:
        """File the deterministic synthetic LPG household under the exact cache key expected by ``CarDriving`` twins."""
        lpg_step = LpgHouseholdConfig.PREPARATION_STEPS[0]
        config = dataclasses.replace(
            LpgHouseholdConfig.preset_couple_both_at_work("Household"),
            data_acquisition_mode=LpgDataAcquisitionMode.USE_COMPUTED_PROFILE,
        )
        requests = list(lpg_step.requests_of(config, parameters, {}))
        assert lpg_step.number_requests is not None
        numbered = list(lpg_step.number_requests(requests))
        key = lpg_step.cache_key_of(numbered[0]).digest
        executor.prepared_series.file(key, TwinComponentCatalog.synthetic_lpg_result())

    def make_isolated(self, spec: TwinComponentSpec, seconds_per_timestep: int) -> IsolatedComponent:
        """Construct one fresh, prepared, isolated instance of ``spec`` at ``seconds_per_timestep``.

        Static components are instantiated directly from their cached resolved configuration and template wiring,
        which avoids constructing unrelated twin siblings. ``DynamicComponent`` subclasses draw from the per-twin
        wired clone pool so dynamic inputs and dispatch outputs match the recorded twin exactly.

        Args:
            spec: The component class and twin specification.
            seconds_per_timestep: Step length in s (60 or 900).

        Returns:
            A freshly prepared :class:`IsolatedComponent`.
        """
        built, _, parameters, prepared_series, configs_by_name, wiring_by_name = self._prepare_twin(
            spec.twin_filename, seconds_per_timestep
        )
        component: cp.Component
        if issubclass(spec.component_class, DynamicComponent):
            pool_key = (spec.twin_filename, seconds_per_timestep, spec.component_name)
            if not self._pool.get(pool_key):
                self._mint_dynamic_clone(spec.twin_filename, seconds_per_timestep)
            component = self._pool[pool_key].pop()
        else:
            resolved_config = copy.deepcopy(configs_by_name[spec.component_name])
            component_ctor: Any = spec.component_class
            component = component_ctor(my_simulation_parameters=parameters, config=resolved_config)
            sources = wiring_by_name[spec.component_name]
            for channel in component.inputs:
                if channel.field_name in sources:
                    channel.source_output = sources[channel.field_name]
                    channel.src_object_name = sources[channel.field_name].component_name
        with CalculationScope.open(label=built.source_energy_system, run_directory=parameters.result_directory):
            component.set_prepared_series(prepared_series)
            component.i_prepare_simulation()
        return IsolatedComponent(component)

"""Shared runner and assertions for the hot-water tank (DHW chain) twin tests."""

import json
import re
from collections import Counter
from functools import cache
from pathlib import Path
from typing import ClassVar, Dict, List, Tuple

import numpy as np
import pandas as pd
import pytest
import yaml

from hisim import hydronics
from hisim.calculation_scope import CalculationScope
from hisim.components.generic_boiler import GenericBoiler, GenericBoilerController
from hisim.components.generic_district_heating import DistrictHeating
from hisim.components.generic_electric_heating import ElectricHeating
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.components.simple_water_storage import SimpleDHWStorage, SimpleDHWStorageConfig
from hisim.components.solar_thermal_system import SolarThermalSystem, SolarThermalSystemConfig
from hisim.components.stratified_dhw_storage import StratifiedDHWStorage, StratifiedDHWStorageConfig
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system


class DhwTwins:
    """The energy-system files with a hot-water tank, and how one winter day of each is run and read.

    The mixed tank and the stratified cylinder publish the outputs read here under the same names.
    """

    #: The repository's root.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The energy-system files with a hot-water tank (run in ``extendedbase2``).
    TWINS: ClassVar[Tuple[str, ...]] = (
        "automatic_default_connections",
        "household_district_heating_building_sizer.composed",
        "household_electric_heating_building_sizer.composed",
        "household_gas_building_sizer.composed",
        "household_gas_solar_thermal",
        "household_gas_solar_thermal_building_sizer.composed",
        "household_heatpump_building_sizer.composed",
        "household_heatpump_car_building_sizer.composed",
        "household_heatpump_solar_thermal_building_sizer.composed",
        "household_heatpump_without_energy_manager.composed",
        "household_hydrogen_boiler_building_sizer.composed",
        "household_oil_building_sizer.composed",
        "household_pellets_building_sizer.composed",
        "household_wood_chips_building_sizer.composed",
    )

    #: Partition of :attr:`TWINS` across the split test modules.
    SPLIT_FILES: ClassVar[Dict[str, Tuple[str, ...]]] = {
        "gas_solar_thermal": (
            "household_gas_solar_thermal",
            "household_gas_solar_thermal_building_sizer.composed",
        ),
        "heatpump_solar_thermal": (
            "household_heatpump_solar_thermal_building_sizer.composed",
        ),
        "heatpump": (
            "automatic_default_connections",
            "household_heatpump_building_sizer.composed",
            "household_heatpump_without_energy_manager.composed",
        ),
        "heatpump_car": (
            "household_heatpump_car_building_sizer.composed",
        ),
        "boilers": (
            "household_gas_building_sizer.composed",
            "household_hydrogen_boiler_building_sizer.composed",
            "household_oil_building_sizer.composed",
            "household_pellets_building_sizer.composed",
            "household_wood_chips_building_sizer.composed",
        ),
        "direct_electric_and_district": (
            "household_district_heating_building_sizer.composed",
            "household_electric_heating_building_sizer.composed",
        ),
    }

    #: The prefix of every controller's requested part-load ratio output.
    REQUESTED_PART_LOAD_RATIO_PREFIX: ClassVar[str] = "RequestedPartLoadRatio"

    #: The car twin reads the generator's driving profile, which a predefined profile does not carry.
    NEEDS_THE_LOAD_PROFILE_GENERATOR: ClassVar[Tuple[str, ...]] = ("household_heatpump_car_building_sizer",)

    #: A January day of 2021 at 900 s, the day the heat-pump flow-booking test runs as well.
    WINTER_DAY: ClassVar[Tuple[str, str]] = ("2021-01-10T00:00:00", "2021-01-11T00:00:00")

    #: The step length of the runs, s.
    SECONDS_PER_TIMESTEP: ClassVar[int] = 900

    #: Per generator class, the output of its booked hot-water heat flow (W).
    BOOKED_DHW_POWER: ClassVar[Dict[str, str]] = {
        GenericBoiler.get_classname(): GenericBoiler.ThermalOutputPowerDhw,
        MoreAdvancedHeatPumpHPLib.get_classname(): MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW,
        DistrictHeating.get_classname(): DistrictHeating.ThermalOutputDhwPower,
        ElectricHeating.get_classname(): ElectricHeating.ThermalOutputDhwPower,
        SolarThermalSystem.get_classname(): SolarThermalSystem.ThermalPowerOutput,
    }

    #: Per generator class, the output of its hot-water circuit's mass flow (kg/s).
    DHW_MASS_FLOW: ClassVar[Dict[str, str]] = {
        GenericBoiler.get_classname(): GenericBoiler.WaterOutputMassFlowDhw,
        MoreAdvancedHeatPumpHPLib.get_classname(): MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW,
        DistrictHeating.get_classname(): DistrictHeating.WaterOutputDhwMassFlowRate,
        ElectricHeating.get_classname(): ElectricHeating.WaterOutputDhwMassFlowRate,
        SolarThermalSystem.get_classname(): SolarThermalSystem.WaterMassFlowOutput,
    }

    #: The first twenty days of January, for a file with a solar collector: its pump first runs on 20 January.
    SOLAR_WINDOW: ClassVar[Tuple[str, str]] = ("2021-01-01T00:00:00", "2021-01-21T00:00:00")

    #: The tank converges its step mean to about the simulator's tolerance, 1e-4 K.
    CIRCUIT_TEMPERATURE_TOLERANCE_IN_KELVIN: ClassVar[float] = 1e-3

    #: The largest share of a file's steps that may reach ``force_convergence`` in a file without a heat pump.
    MAXIMAL_FORCED_STEP_SHARE: ClassVar[float] = 0.005

    #: The same share for a file with the stratified cylinder. Its layers answer a change of the charge less evenly than a
    #: mixed tank, so some charges have not settled to the simulator's tolerance when ``force_convergence`` begins with the
    #: 13th pass: the boiler heats the return of the pass before, so the ratio swings around its value and settles slowly.
    #: In the gas houses with a collector these are 49 of the window's 1,920 steps (2.6 %). What counts is where such a
    #: charge ends (:attr:`FORCED_CHARGE_TOLERANCE_IN_KELVIN`).
    MAXIMAL_FORCED_STEP_SHARE_WITH_LAYERS: ClassVar[float] = 0.03

    #: How far from its target a charge of a layered tank may end in a forced step that it fills only in part, in K.
    FORCED_CHARGE_TOLERANCE_IN_KELVIN: ClassVar[float] = 0.1

    @classmethod
    @cache
    def run(cls, name: str, directory: str) -> Tuple[pd.DataFrame, Tuple[int, ...], Tuple[bool, ...], Dict[str, str]]:
        """Simulate ``energy_systems/<name>.energy_system.yaml`` at 900 s over its window (:meth:`window`).

        Returns:
            The result frame, the passes and the ``force_convergence`` flag of every step, and per charging circuit
            of the tank (``"primary"``, ``"secondary"``) the ``"<component>|<classname>"`` owner description.
        """
        source = cls.ROOT / "energy_systems" / f"{name}.energy_system.yaml"
        model = yaml.safe_load(source.read_text(encoding="utf-8"))
        if name.split(".", maxsplit=1)[0] not in cls.NEEDS_THE_LOAD_PROFILE_GENERATOR:
            for entry in model["components"].values():
                if str(entry.get("class", "")).endswith("LpgHousehold"):
                    entry.setdefault("config", {})["data_acquisition_mode"] = "USE_PREDEFINED_PROFILE"
        work = Path(directory)
        energy_system = work / f"{name.replace('.', '_')}.energy_system.yaml"
        energy_system.write_text(yaml.safe_dump(model, sort_keys=False), encoding="utf-8")
        parameters_path = work / "winter_day.simulation.yaml"
        start, end = cls.window(name)
        parameters_path.write_text(
            yaml.safe_dump(
                {
                    "start_date": start,
                    "end_date": end,
                    "seconds_per_timestep": cls.SECONDS_PER_TIMESTEP,
                    "country": "DE",
                    "logging_level": 3,
                    "post_processing_options": [],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        results_directory = work / "results"
        with CalculationScope.open(label=str(energy_system), run_directory=str(results_directory)):
            parameters = SimulationParametersReader.read(parameters_path)
            parameters.result_directory = str(results_directory)
            built = build_energy_system(energy_system, parameters, assembly_resolver=None)
            simulator = built.simulator
            passes: List[int] = []
            forced: List[bool] = []
            process_one_timestep = simulator.process_one_timestep

            def counting(step, stsv):  # the iteration count the simulator returns per step
                result = process_one_timestep(step, stsv)
                passes.append(result[1])
                forced.append(bool(result[2]))
                return result

            setattr(simulator, "process_one_timestep", counting)  # noqa: B010  # wrap bound method for step counting
            # read before the run: the simulator releases its components when it has finished
            circuits = cls.circuit_generators(simulator)
            simulator.run_all_timesteps()
            results = simulator.results_data_frame
        return results, tuple(passes), tuple(forced), circuits

    @classmethod
    def window(cls, name: str) -> Tuple[str, str]:
        """The simulated window: :attr:`SOLAR_WINDOW` for a file with a solar collector, :attr:`WINTER_DAY` else."""
        text = (cls.ROOT / "energy_systems" / f"{name}.energy_system.yaml").read_text(encoding="utf-8")
        has_collector = (
            SolarThermalSystemConfig.MAIN_CLASS in text
            or SolarThermalSystem.get_full_classname() in text
            or "solar_thermal" in name
        )
        return cls.SOLAR_WINDOW if has_collector else cls.WINTER_DAY

    @classmethod
    def maximal_forced_step_share(cls, results: pd.DataFrame) -> float:
        """The bound on the forced steps of a run, by its kind of tank."""
        return cls.MAXIMAL_FORCED_STEP_SHARE_WITH_LAYERS if cls.has_layers(results) else cls.MAXIMAL_FORCED_STEP_SHARE

    @classmethod
    def has_layers(cls, results: pd.DataFrame) -> bool:
        """Whether the run's tank is the stratified cylinder: only that one reports its substeps."""
        marker = f"{cls.tank_name(results)} - {StratifiedDHWStorage.NumberOfSubsteps} ["
        return any(name.startswith(marker) for name in results.columns)

    @classmethod
    def circuit_generators(cls, simulator) -> Dict[str, str]:
        """Per charging circuit of the tank, the column prefix of its generator's booked hot-water heat flow."""
        (tank,) = [
            wrapped.my_component
            for wrapped in simulator.wrapped_components
            if isinstance(wrapped.my_component, (SimpleDHWStorage, StratifiedDHWStorage))
        ]
        circuits = {}
        for circuit, channel in (
            ("primary", tank.water_mass_flow_rate_heat_generator_input_channel),
            ("secondary", tank.water_mass_flow_rate_secondary_heat_generator_input_channel),
        ):
            if channel.src_object_name is None:
                continue
            generator = [
                wrapped.my_component
                for wrapped in simulator.wrapped_components
                if wrapped.my_component.component_name == channel.src_object_name
            ][0]
            circuits[circuit] = f"{channel.src_object_name}|{type(generator).get_classname()}"
        return circuits

    @staticmethod
    def column(results: pd.DataFrame, component: str, field: str) -> np.ndarray:
        """One output's values, by component name and field name."""
        matches = [name for name in results.columns if name.startswith(f"{component} - {field} [")]
        assert len(matches) == 1, (component, field, matches)
        values: np.ndarray = results[matches[0]].to_numpy(dtype=float)
        return values

    @classmethod
    def tank_name(cls, results: pd.DataFrame) -> str:
        """The tank's component name: the one component with a ``ThermalEnergyUnmetDHWInWattHour`` output."""
        marker = f" - {SimpleDHWStorage.ThermalEnergyUnmetDHWInWattHour} ["
        owners = [name.split(" - ")[0] for name in results.columns if marker in name]
        assert len(owners) == 1, owners
        return str(owners[0])


def every_file_with_a_tank_is_listed() -> None:
    """Fail when an energy-system file builds a hot-water tank and is not listed."""
    listed = set(DhwTwins.TWINS)
    found = set()
    markers = (
        SimpleDHWStorageConfig.MAIN_CLASS,
        StratifiedDHWStorageConfig.MAIN_CLASS,
        "dhw/indirect_cylinder",
        "dhw/stratified_cylinder",
    )
    for path in sorted((DhwTwins.ROOT / "energy_systems").glob("*.energy_system.yaml")):
        text = path.read_text(encoding="utf-8")
        if any(marker in text for marker in markers):
            found.add(path.name[: -len(".energy_system.yaml")])
    assert found <= listed, sorted(found - listed)


def check_tank_closure(results: pd.DataFrame) -> None:
    """The tank's balance closes on every step to a millionth of the step's largest term."""
    tank = DhwTwins.tank_name(results)
    seconds_per_timestep = DhwTwins.SECONDS_PER_TIMESTEP
    primary_in_watt_hour = DhwTwins.column(results, tank, SimpleDHWStorage.ThermalEnergyFromHeatGenerator)
    secondary_in_watt_hour = DhwTwins.column(results, tank, SimpleDHWStorage.ThermalEnergyFromSecondaryHeatGenerator)
    tap_in_watt_hour = DhwTwins.column(results, tank, SimpleDHWStorage.ThermalEnergyConsumptionDHW)
    loss_in_watt_hour = (
        DhwTwins.column(results, tank, SimpleDHWStorage.HeatLossInWatt)
        + DhwTwins.column(results, tank, SimpleDHWStorage.HeatToHeatedZoneInWatt)
    ) * seconds_per_timestep / 3600.0
    stored_in_watt_hour = DhwTwins.column(results, tank, SimpleDHWStorage.ThermalEnergyIncreaseInStorage)
    residual_in_watt_hour = (
        primary_in_watt_hour + secondary_in_watt_hour - tap_in_watt_hour - loss_in_watt_hour - stored_in_watt_hour
    )
    largest_in_watt_hour = np.maximum.reduce(
        [
            abs(primary_in_watt_hour),
            abs(secondary_in_watt_hour),
            abs(tap_in_watt_hour),
            abs(loss_in_watt_hour),
            abs(stored_in_watt_hour),
        ]
    )
    assert np.all(np.abs(residual_in_watt_hour) <= 1e-6 * largest_in_watt_hour + 1e-9), float(
        np.max(np.abs(residual_in_watt_hour))
    )
    # the tap drew on some step of the day, so the check covered the valve
    assert np.any(tap_in_watt_hour > 0.0)


def check_circuits(results: pd.DataFrame, circuits: Dict[str, str]) -> int:
    """Every charging circuit: the generator books the heat the tank received; returns how many were checked."""
    tank = DhwTwins.tank_name(results)
    received_field = {
        "primary": SimpleDHWStorage.ThermalPowerFromHeatGenerator,
        "secondary": SimpleDHWStorage.ThermalPowerFromSecondaryHeatGenerator,
    }
    checked = 0
    for circuit, owner in circuits.items():
        component, classname = owner.split("|")
        booked_in_watt = DhwTwins.column(results, component, DhwTwins.BOOKED_DHW_POWER[classname])
        received_in_watt = DhwTwins.column(results, tank, received_field[circuit])
        mass_flow_in_kg_per_second = DhwTwins.column(results, component, DhwTwins.DHW_MASS_FLOW[classname])
        tolerance_in_watt = (
            mass_flow_in_kg_per_second
            * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K
            * DhwTwins.CIRCUIT_TEMPERATURE_TOLERANCE_IN_KELVIN
        )
        difference_in_watt = np.abs(booked_in_watt - received_in_watt)
        assert np.all(difference_in_watt <= tolerance_in_watt + 1e-6), (circuit, float(np.max(difference_in_watt)))
        assert np.any(booked_in_watt > 0.0), f"the {circuit} circuit never charged in the window"
        checked += 1
    return checked


def record_histogram(name: str, passes: Tuple[int, ...], forced: Tuple[bool, ...]) -> Dict[str, object]:
    """Write the file's iterations-per-step histogram to ``results/iteration_histogram/<name>.json``."""
    summary: Dict[str, object] = {
        "file": f"energy_systems/{name}.energy_system.yaml",
        "seconds_per_timestep": DhwTwins.SECONDS_PER_TIMESTEP,
        "period": list(DhwTwins.window(name)),
        "steps": len(passes),
        "mean_passes": float(np.mean(passes)),
        "max_passes": int(max(passes)),
        "steps_at_force_convergence": int(sum(forced)),
        "histogram": {str(count): number for count, number in sorted(Counter(passes).items())},
    }
    directory = DhwTwins.ROOT / "results" / "iteration_histogram"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', name)}.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    return summary


def partial_part_load_steps(results: pd.DataFrame) -> np.ndarray:
    """Return, per step, whether some controller ran its device at a part-load ratio strictly between 0 and 1 on it."""
    columns = [
        column
        for column in results.columns
        if column.split(" - ", 1)[-1].startswith(DhwTwins.REQUESTED_PART_LOAD_RATIO_PREFIX)
    ]
    running: np.ndarray = np.zeros(len(results), dtype=bool)
    for column in columns:
        ratios = results[column].to_numpy(dtype=float)
        running |= (ratios > 0.0) & (ratios < 1.0)
    return running


def largest_miss_of_a_forced_charge_in_kelvin(results: pd.DataFrame, forced: Tuple[bool, ...]) -> float:
    """Return how far from its target the farthest hot-water charge ended among the forced steps a charge fills in part, in K.

    A charge that fills only a part of the step has to end at the controller's target. A forced step stops the search for
    that part early, so the miss tells whether the charge had settled in substance. It is 0 without such a step.
    """
    ends = [column for column in results.columns if f" - {StratifiedDHWStorage.ChargeControlTemperatureAtEndOfStepInCelsius} [" in column]
    targets = [column for column in results.columns if f" - {GenericBoilerController.TargetTemperatureDhwInCelsius} [" in column]
    ratios = [column for column in results.columns if f" - {GenericBoilerController.RequestedPartLoadRatioDhw} [" in column]
    assert (len(ends), len(targets), len(ratios)) == (1, 1, 1), (ends, targets, ratios)
    ratio = results[ratios[0]].to_numpy(dtype=float)
    is_meant = np.array(forced, dtype=bool) & (ratio > 0.0) & (ratio < 1.0)
    misses = np.abs(results[ends[0]].to_numpy(dtype=float) - results[targets[0]].to_numpy(dtype=float))[is_meant]
    return float(misses.max(initial=0.0))


def check_file(name: str, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Run one file and apply the three checks."""
    results, passes, forced, circuits = DhwTwins.run(name, str(tmp_path_factory.mktemp(name.replace(".", "_"))))
    check_tank_closure(results)
    assert check_circuits(results, circuits) >= 1, circuits
    classnames = {owner.split("|")[1] for owner in circuits.values()}
    summary = record_histogram(name, passes, forced)
    if MoreAdvancedHeatPumpHPLib.get_classname() not in classnames:
        forced_steps = np.array(forced, dtype=bool)
        forced_part_load_steps = np.flatnonzero(forced_steps & partial_part_load_steps(results)).tolist()
        assert int(forced_steps.sum()) <= DhwTwins.maximal_forced_step_share(results) * len(passes), (
            f"{int(forced_steps.sum())} forced steps, more than the bound allows; the forced steps with a part-load "
            f"ratio strictly between 0 and 1 are {forced_part_load_steps}, which the part-load rule should settle.",
            summary,
        )
        if DhwTwins.has_layers(results):
            miss_in_kelvin = largest_miss_of_a_forced_charge_in_kelvin(results, forced)
            assert miss_in_kelvin <= DhwTwins.FORCED_CHARGE_TOLERANCE_IN_KELVIN, (miss_in_kelvin, summary)

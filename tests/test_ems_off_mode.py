"""The energy manager's off mode keeps the battery but sends no incentive signals.

The composed heat-pump house exposes ``incentive_signals_are_on`` on its ``control`` import. A
one-week run with that parameter set to ``false`` checks the wiring end to end: the building's
set-temperature modifier stays zero in every step, while the battery still charges. A fast test
holds the off-mode expansion against the default expansion, so only the switch can differ.
"""

from pathlib import Path
from typing import ClassVar, Tuple

import numpy as np
import pandas as pd
import pytest
import yaml

from hisim.components import advanced_battery_bslib
from hisim.components.controller_l2_energy_management_system import EMSConfig, L2GenericEnergyManagementSystem
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.executor import run_energy_system
from hisim.energy_system.loader import parse_energy_system
from hisim.energy_system.model import DefaultInputs


class OffWeek:
    """One spring week of the composed heat-pump house with the energy manager's incentives off."""

    #: The repository root.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The composed heat-pump file.
    COMPOSED: ClassVar[str] = "household_heatpump_building_sizer.composed.energy_system.yaml"

    #: Component addresses in the composed heat-pump file.
    EMS_COMPONENT: ClassVar[str] = "control-EMS"
    BATTERY_COMPONENT: ClassVar[str] = "battery-battery-Battery"

    #: A week with PV surplus and some heating.
    WINDOW: ClassVar[Tuple[str, str]] = ("2021-04-12T00:00:00", "2021-04-19T00:00:00")

    #: The step length, in s.
    SECONDS_PER_TIMESTEP: ClassVar[int] = 900

    @classmethod
    def with_incentives_off(cls) -> str:
        """The composed heat-pump YAML with ``imports.control.parameters.incentive_signals_are_on = False``."""
        source = cls.ROOT / "energy_systems" / cls.COMPOSED
        document = yaml.safe_load(source.read_text(encoding="utf-8"))
        document["imports"]["control"].setdefault("parameters", {})["incentive_signals_are_on"] = False
        return str(yaml.safe_dump(document, sort_keys=False))

    @classmethod
    def run(cls, work: Path) -> pd.DataFrame:
        """Run the off-mode house for one week and return its result columns.

        Args:
            work: The directory that holds the derived input and the run's results.

        Returns:
            One column per component output, in W, K or another port's own unit.
        """
        raw_text = cls.with_incentives_off()
        assert "USE_COMPUTED_PROFILE" in raw_text
        energy_system = work / "household_heatpump_building_sizer.off.energy_system.yaml"
        energy_system.write_text(
            raw_text.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"), encoding="utf-8"
        )

        start, end = cls.WINDOW
        parameters = work / "off_week.simulation.yaml"
        parameters.write_text(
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
        built = run_energy_system(energy_system, parameters, result_directory=str(work / "results"))
        return built.simulator.results_data_frame

    @staticmethod
    def column(results: pd.DataFrame, component: str, field: str) -> np.ndarray:
        """Return the one result column of ``component``'s output ``field``.

        Args:
            results: The run's result columns.
            component: The runtime component name.
            field: The output's field name.

        Returns:
            The column as an array of floats.
        """
        matches = [name for name in results.columns if name.startswith(f"{component} - {field} [")]
        assert len(matches) == 1, (component, field, matches)
        values: np.ndarray = results[matches[0]].to_numpy(dtype=float)
        return values


@pytest.mark.base
def test_the_off_variant_is_the_battery_variant_with_only_the_switch_changed() -> None:
    """Catches an off-mode parameter that also rewires the house or drops the battery, and an energy manager that is off by default."""
    resolver = AssemblyResolver.default()
    on_model, _ = expand_imports(
        parse_energy_system(OffWeek.ROOT / "energy_systems" / OffWeek.COMPOSED), resolver=resolver
    )
    off_model, _ = expand_imports(parse_energy_system(OffWeek.with_incentives_off()), resolver=resolver)

    # The expansion leaves out a value the file does not state, so the preset's stands.
    preset = EMSConfig.preset_optimize_own_consumption(OffWeek.EMS_COMPONENT.split("-")[1])
    assert on_model.components[OffWeek.EMS_COMPONENT].config.get("incentive_signals_are_on", preset.incentive_signals_are_on) is True
    assert set(off_model.components) == set(on_model.components)
    for name, entry in on_model.components.items():
        if name == OffWeek.EMS_COMPONENT:
            assert off_model.components[name].config == {**entry.config, "incentive_signals_are_on": False}
            assert off_model.components[name].model_copy(update={"config": entry.config}) == entry
        else:
            assert off_model.components[name] == entry


@pytest.mark.base
def test_the_car_twin_wires_the_off_signal_through_the_declared_default() -> None:
    """Catches a declarative car house leaving the L1 controller without the energy manager's off signal."""
    from pylpg.lpgdata import ChargingStationSets  # pylint: disable=import-outside-toplevel

    from hisim.components import controller_l1_generic_ev_charge  # pylint: disable=import-outside-toplevel
    from hisim.simulationparameters import SimulationParameters  # pylint: disable=import-outside-toplevel

    twin, _ = expand_imports(
        parse_energy_system(
            OffWeek.ROOT / "energy_systems" / "household_heatpump_car_building_sizer.composed.energy_system.yaml"
        ),
        resolver=AssemblyResolver.default(),
    )
    charge_controller = twin.all_components()["car-L1EVChargeControl"]

    default_sources = [item.source for item in charge_controller.inputs if isinstance(item, DefaultInputs)]
    assert OffWeek.EMS_COMPONENT in default_sources

    built_controller = controller_l1_generic_ev_charge.L1Controller(
        my_simulation_parameters=SimulationParameters.one_day_only(2021, 900),
        config=controller_l1_generic_ev_charge.ChargingStationConfig.for_charging_station_set(
            "L1EVChargeControl_1", ChargingStationSets.Charging_At_Home_with_11_kW
        ),
    )
    defaults = built_controller.default_connections.get(L2GenericEnergyManagementSystem.get_classname())
    assert defaults is not None
    assert any(conn.source_output_name == L2GenericEnergyManagementSystem.SurplusControlIsOff for conn in defaults)


@pytest.mark.extendedbase
def test_the_off_variant_never_raises_the_building_and_still_charges_the_battery(tmp_path: Path) -> None:
    """Catches an off variant that still sends incentives or leaves the battery idle.

    Every step of a spring week with PV surplus has to publish zero building, buffer and hot-water modifiers,
    a zero heat-pump power target, and 1 on ``SurplusControlIsOff``. The battery's charging power over the same
    steps has to add up to substantial charged energy (measured ~71.6 kWh in the spring week with the 16.5 kWh
    shipped-profile battery; floor 50 kWh).
    """
    results = OffWeek.run(tmp_path)
    for incentive_field in (
        L2GenericEnergyManagementSystem.BuildingTemperatureModifierInKelvin,
        L2GenericEnergyManagementSystem.SpaceHeatingWaterStorageTemperatureModifier,
        L2GenericEnergyManagementSystem.DomesticHotWaterStorageTemperatureModifier,
        L2GenericEnergyManagementSystem.HeatPumpElectricalPowerTargetInWatt,
    ):
        values = OffWeek.column(results, OffWeek.EMS_COMPONENT, incentive_field)
        assert len(values) > 0
        assert np.array_equal(values, np.zeros_like(values)), incentive_field

    off_signal = OffWeek.column(
        results, OffWeek.EMS_COMPONENT, L2GenericEnergyManagementSystem.SurplusControlIsOff
    )
    assert np.array_equal(off_signal, np.ones_like(off_signal))

    battery_charging_power_in_watt = OffWeek.column(
        results, OffWeek.BATTERY_COMPONENT, advanced_battery_bslib.Battery.ChargingPower
    )
    assert len(battery_charging_power_in_watt) == len(off_signal)
    charged_energy_in_kwh = battery_charging_power_in_watt.sum() * OffWeek.SECONDS_PER_TIMESTEP / 3.6e6
    # Measured ~71.6 kWh in the 2021-04-12..19 spring week with the 16.5 kWh shipped-profile battery;
    # 50 kWh discriminates active dispatch from a trickle.
    assert charged_energy_in_kwh > 50.0

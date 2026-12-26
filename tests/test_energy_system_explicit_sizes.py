"""Tests that a size written into an energy-system file reaches the component unchanged.

A battery and a heat pump are sized by the system around them when their preset leaves the size
``AUTO``: the battery from the household's yearly consumption and the photovoltaic peak power
beside it, the heat pump from the heating load of the building it heats. A caller who knows the device writes the size into the entry's
sparse ``config:`` block instead, for example::

    MoreAdvancedHeatPumpHPLib:
      preset: air_water
      config:
        set_thermal_output_power_in_watt: 8000

The tests below take the recorded heat-pump twin, pin sizes on it and configure it exactly as a
run does (group expansion, class binding, sizing kernel). They check that the pinned numbers come
out unchanged, that the component sized from the heat pump follows the pinned power, that a battery
with only one of its two sizes pinned is refused ("state both or neither", ``EF-4J``), and that the
same file without the pins still sizes both devices from their laws. The same refusal reaches a
Python setup through the sizing kernel it calls.
"""

from pathlib import Path
from typing import Any, ClassVar, Dict, Optional, Sequence, Tuple

import pytest

from hisim.components.advanced_battery_bslib import BatteryConfig
from hisim.components.generic_pv_system import PVSystemConfig
from hisim.components.more_advanced_heat_pump.defrost import AirSourceDefrost
from hisim.config import SizingContext, resolve_all
from hisim.config.laws import ConfigSizingError
from hisim.energy_system import EnergySystemErrorId, EnergySystemSizingError, expand_groups
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.configure import ConfiguredSystem, configure_energy_system
from hisim.energy_system.loader import load_energy_system
from hisim.loadtypes import InstallationLocation
from hisim.simulationparameters import SimulationParameters


class PinnedTwin:
    """Loads the recorded heat-pump twin, optionally with pinned sizes, and configures it.

    The twin is edited as plain YAML data rather than as text, so the test does not depend on the
    file's formatting. Both the heat pump and the battery are top-level components; a re-recording
    that moves either fails the edit with a ``KeyError`` naming the missing key.
    """

    #: The canonical composed file of the heat-pump building-sizer setup.
    TWIN: ClassVar[Path] = (
        Path(__file__).resolve().parents[1]
        / "energy_systems"
        / "household_heatpump_building_sizer.composed.energy_system.yaml"
    )

    #: Entry names in the expanded composed file.
    HEAT_PUMP: ClassVar[str] = "heating-HeatPump"
    BATTERY: ClassVar[str] = "battery-battery-Battery"
    BUFFER: ClassVar[str] = "heating-Buffer"
    PV: ClassVar[str] = "pv-pv_system-PVSystem"

    @classmethod
    def configure(
        cls,
        heat_pump: Optional[Dict[str, Any]] = None,
        battery: Optional[Dict[str, Any]] = None,
    ) -> ConfiguredSystem:
        """Configures the twin with the given fields added to its entries.

        Example: ``PinnedTwin.configure(heat_pump={"set_thermal_output_power_in_watt": 8000})``
        configures the twin with an 8 kW heat pump and everything else as recorded. The edited
        document is handed to the loader as YAML text, so nothing is written to disk.

        Args:
            heat_pump: Fields to add to the heat pump's ``config:`` block, or ``None`` for none.
            battery: Fields to add to the battery's ``config:`` block, or ``None`` for none.

        Returns:
            The configured system: every configuration built and sized.
        """
        expanded_imports, _ = expand_imports(load_energy_system(cls.TWIN), AssemblyResolver.default())
        components = dict(expanded_imports.components)
        # The fixture is about the explicit sizes, not the local generator: use the shipped profile
        # and the year its sizing fact sums, so the test stays offline and deterministic.
        household = components["Household"]
        components["Household"] = household.model_copy(
            update={"config": {**household.config, "data_acquisition_mode": "USE_PREDEFINED_PROFILE"}}
        )
        if heat_pump:
            entry = components[cls.HEAT_PUMP]
            components[cls.HEAT_PUMP] = entry.model_copy(update={"config": {**entry.config, **heat_pump}})
        if battery:
            entry = components[cls.BATTERY]
            components[cls.BATTERY] = entry.model_copy(update={"config": {**entry.config, **battery}})
        updated = expanded_imports.model_copy(update={"components": components})
        expanded, _ = expand_groups(updated)
        return configure_energy_system(expanded, simulation_parameters=SimulationParameters.one_day_only(year=2021))

    @staticmethod
    def facts_read(configured: ConfiguredSystem, consumer: str, fact: str) -> Sequence[Any]:
        """Returns the values of a fact one entry read while it was sized, one per provider.

        Example: ``PinnedTwin.facts_read(configured, "Battery", "pv_peak_power_in_watt")`` gives
        the peak power of every array the battery was sized to; the twin has one array, so one value.

        Args:
            configured: The configured system whose sizing report is read.
            consumer: The entry name of the component that read the fact.
            fact: The fact's name, e.g. ``"heating_load_in_watt"``.

        Returns:
            The values read, one per providing entry, in the report's order.
        """
        return [
            lookup.value
            for lookup in configured.report.lookups
            if lookup.consumer == consumer and lookup.fact == fact
        ]


@pytest.mark.base
class TestExplicitSizes:
    """hisim-component-physics-4g9.2: a stated battery capacity and heat-pump power are the sizes the run builds."""

    def test_pinned_sizes_reach_the_components_unchanged(self) -> None:
        """Each pinned field comes out of the sizing kernel exactly as written."""
        configured = PinnedTwin.configure(
            heat_pump={"set_thermal_output_power_in_watt": 8000.0},
            battery={
                "custom_battery_capacity_generic_in_kilowatt_hour": 15.0,
                "custom_pv_inverter_power_generic_in_watt": 6000.0,
            },
        )

        assert configured.config_of(PinnedTwin.HEAT_PUMP).set_thermal_output_power_in_watt == 8000.0
        battery = configured.config_of(PinnedTwin.BATTERY)
        assert battery.custom_battery_capacity_generic_in_kilowatt_hour == 15.0
        assert battery.custom_pv_inverter_power_generic_in_watt == 6000.0

    def test_the_buffer_follows_a_pinned_heat_pump(self) -> None:
        """The buffer reads the heat pump's resolved power, so a pinned machine gets its own vessel."""
        auto = PinnedTwin.configure()
        pinned = PinnedTwin.configure(heat_pump={"set_thermal_output_power_in_watt": 8000.0})

        auto_power_in_kilowatt = auto.config_of(PinnedTwin.HEAT_PUMP).set_thermal_output_power_in_watt / 1e3
        auto_volume_in_liter = auto.config_of(PinnedTwin.BUFFER).volume_heating_water_storage_in_liter
        pinned_volume_in_liter = pinned.config_of(PinnedTwin.BUFFER).volume_heating_water_storage_in_liter
        assert auto_power_in_kilowatt != pytest.approx(8.0)
        assert pinned_volume_in_liter / 8.0 == pytest.approx(auto_volume_in_liter / auto_power_in_kilowatt, rel=1e-3)

    @pytest.mark.parametrize(
        ("stated", "left"),
        [
            (("custom_battery_capacity_generic_in_kilowatt_hour", 15.0), "custom_pv_inverter_power_generic_in_watt"),
            (("custom_pv_inverter_power_generic_in_watt", 6000.0), "custom_battery_capacity_generic_in_kilowatt_hour"),
        ],
    )
    def test_a_battery_with_one_size_pinned_is_refused(self, stated: Tuple[str, float], left: str) -> None:
        """Catches a battery built with one stated size and the other from its PV law, a C-rate nobody chose.

        Before the owner's decision of 2026-10-15 a capacity pinned alone kept the inverter power the
        law gives (15 kWh with 7 500 W on this twin). Now the kernel refuses it, naming both fields,
        the value stated and the remedy, at the battery's entry.
        """
        field_name, value = stated
        with pytest.raises(EnergySystemSizingError) as caught:
            PinnedTwin.configure(battery={field_name: value})

        assert caught.value.error_id is EnergySystemErrorId.SIZING_STATED_IN_PART
        assert caught.value.location == f"components.{PinnedTwin.BATTERY}"
        message = str(caught.value)
        assert f"{field_name} = {value!r} is stated and {left} is left AUTO" in message
        assert caught.value.problem.endswith("state both or neither.")

    def test_without_pins_both_devices_are_sized_by_their_laws(self) -> None:
        """Regression: the recorded twin still sizes the heat pump from the building and the battery from its facts."""
        configured = PinnedTwin.configure()

        heating_loads = PinnedTwin.facts_read(configured, PinnedTwin.HEAT_PUMP, "heating_load_in_watt")
        assert len(heating_loads) == 1
        heat_pump = configured.config_of(PinnedTwin.HEAT_PUMP)
        expected_power = AirSourceDefrost.sized_thermal_output_power_in_watt(
            heating_load_in_watt=heating_loads[0],
            group_id=heat_pump.group_id,
            heating_reference_temperature_in_celsius=heat_pump.heating_reference_temperature_in_celsius,
            flow_temperature_in_celsius=heat_pump.flow_temperature_in_celsius,
        )
        assert heat_pump.set_thermal_output_power_in_watt == pytest.approx(expected_power, rel=1e-12)
        # The battery's capacity reads the shipped CHR01 consumption (2,972 kWh/a -> 16.28 kWh -> 16.5 kWh)
        # and sums every array's peak power (22.27 kWp -> 33.4 kWh cap); consumption drives it here.
        consumption = PinnedTwin.facts_read(
            configured, PinnedTwin.BATTERY, "household_electricity_consumption_in_kwh_per_year"
        )
        pv_power_in_watt = sum(PinnedTwin.facts_read(configured, PinnedTwin.BATTERY, "pv_peak_power_in_watt"))
        assert len(consumption) == 1 and consumption[0] > 0
        assert pv_power_in_watt > 0
        battery = configured.config_of(PinnedTwin.BATTERY)
        assert battery.custom_battery_capacity_generic_in_kilowatt_hour == 16.5
        assert battery.custom_pv_inverter_power_generic_in_watt == 8_250.0


@pytest.mark.base
class TestBothSizesInAPythonSetup:
    """A Python setup sizing a battery through the kernel gets the same refusal as a file."""

    @staticmethod
    def battery(**sizes: float) -> BatteryConfig:
        """The fleet's battery preset with the given sizes stated."""
        config = BatteryConfig.preset_sized_to_pv("Battery")
        config.installation_location = InstallationLocation.UNHEATED_SPACE
        for field_name, value in sizes.items():
            setattr(config, field_name, value)
        return config

    def test_resolve_all_refuses_a_capacity_without_its_power(self) -> None:
        """Catches the setup route (``resolve_all`` over the configs) accepting a battery stated in part."""
        pv = PVSystemConfig.preset_rooftop("PVSystem")
        with pytest.raises(ConfigSizingError, match="state both or neither"):
            resolve_all([pv, self.battery(custom_battery_capacity_generic_in_kilowatt_hour=10.0)])

    def test_resolve_refuses_a_power_without_its_capacity(self) -> None:
        """Catches ``config.resolve`` against a hand-built context accepting a battery stated in part."""
        config = self.battery(custom_pv_inverter_power_generic_in_watt=5000.0)
        with pytest.raises(ConfigSizingError, match="custom_pv_inverter_power_generic_in_watt = 5000.0 is stated"):
            config.resolve(
                SizingContext(
                    household_electricity_consumption_in_kwh_per_year=4_000.0,
                    pv_peak_power_in_watt=(10000.0,),
                    technical_room_location=InstallationLocation.UNHEATED_SPACE,
                )
            )

    def test_both_stated_or_neither_is_sized(self) -> None:
        """Regression: both sizes stated stay as written; neither stated follows the laws."""
        context = SizingContext(
            household_electricity_consumption_in_kwh_per_year=4_000.0,
            pv_peak_power_in_watt=(8_000.0,),
            technical_room_location=InstallationLocation.UNHEATED_SPACE,
        )
        both = self.battery(
            custom_battery_capacity_generic_in_kilowatt_hour=10.0, custom_pv_inverter_power_generic_in_watt=5000.0
        ).resolve(context)
        neither = self.battery().resolve(context)

        assert both.custom_battery_capacity_generic_in_kilowatt_hour == 10.0
        assert both.custom_pv_inverter_power_generic_in_watt == 5000.0
        assert (
            neither.custom_battery_capacity_generic_in_kilowatt_hour,
            neither.custom_pv_inverter_power_generic_in_watt,
        ) == (12.0, 6000.0)

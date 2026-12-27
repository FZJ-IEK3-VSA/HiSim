"""Device identities for a translated RenoVisor stage, for stage-to-stage exchange comparison.

Each stage of a staged plan is translated from its own request against the unrenovated building, so two
stages can put two different devices under one component name and asset class: an air-source heat pump in
stage 1 and a ground-source heat pump in stage 2 (both `heating-HeatPump` of class `HEAT_PUMP`), a 5 kWh
battery with 2,500 W in stage 1 and 5,000 W in stage 2 (`storage-Battery` of class `BATTERY`), or solar
arrays on one roof face with different module area shares. Recording each device's identity in the
stage's `EconomicsStageRecord` lets `python -m hisim.economics staged` tell a kept device apart from an
exchanged one.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from hisim.economics.facts import ExistingAssetRegister
from hisim.economics.staged_record import BatteryDevice, HeatGeneratorDevice, PvArrayDevice, StageDevice
from hisim.loadtypes import ComponentType
from hisim.renovisor.constants import BatteryLaw
from hisim.renovisor.economics_assets import DeviceAssets
from hisim.renovisor.request import House


class StageDeviceRecords:
    """Builds the per-subject `StageDevice` map of one translated RenoVisor calculation."""

    @classmethod
    def of_stage(
        cls,
        house: House,
        generator_component: Optional[str],
        plan_twin: Optional[Any],
        purchased_sizes: Mapping[str, float],
        array_devices: Mapping[str, PvArrayDevice],
    ) -> Dict[str, StageDevice]:
        """Return subject -> `StageDevice` for the heat generator, battery and solar arrays of one stage.

        Args:
            house: The renovated house model.
            generator_component: The space-heating generator's component name in the twin, or None.
            plan_twin: The realized twin (`RealizedTwin`) for this stage, or None in unit tests without one.
            purchased_sizes: Rated battery capacity by subject when faded by state of health.
            array_devices: Solar PV array identities by component name (`SolarArrayCosts.devices`).

        Returns:
            Mapping from cost subject name to its `StageDevice` identity.
        """
        devices: Dict[str, StageDevice] = {}
        if generator_component:
            devices[generator_component] = HeatGeneratorDevice(type_of_system=house.heating.type_of_system.value)
        battery_device = cls._battery(house, plan_twin, purchased_sizes)
        if battery_device is not None:
            devices[DeviceAssets.of_measure("battery_system").component] = battery_device
        devices.update(array_devices)
        return devices

    @staticmethod
    def _battery(
        house: House, plan_twin: Optional[Any], purchased_sizes: Mapping[str, float]
    ) -> Optional[BatteryDevice]:
        """Return the battery's rated capacity (kWh) and inverter power (W), or None when the house has none."""
        if house.battery is None:
            return None
        component = DeviceAssets.of_measure("battery_system").component
        if plan_twin is not None:
            config = next((cfg for name, _cls, cfg in plan_twin.components if name == component), None)
            if config is None:
                return None
            capacity_in_kwh = purchased_sizes.get(component, float(config.custom_battery_capacity_generic_in_kilowatt_hour))
            power_in_watt = float(config.custom_pv_inverter_power_generic_in_watt)
        else:
            stated_capacity = house.battery.custom_battery_capacity_generic_in_kilowatt_hour
            if stated_capacity is None:
                return None
            capacity_in_kwh = float(stated_capacity)
            power_in_watt = (
                float(house.battery.power_in_watt)
                if house.battery.power_in_watt is not None
                else capacity_in_kwh * BatteryLaw.INVERTER_WATT_PER_KILOWATT_HOUR
            )
        return BatteryDevice(capacity_in_kwh=capacity_in_kwh, power_in_watt=power_in_watt) if capacity_in_kwh > 0.0 and power_in_watt > 0.0 else None


class ReplacedSubjects:
    """Which subjects of the do-nothing reference a measure's subject replaces (hisim-ryw1).

    A plan row names the reference rows its subject takes over, so a reader sees that the external
    insulation replaces the facade's like-for-like renewal rather than coming on top of it. The
    answer is the translator's own ``replaced_by_asset_classes``, as the existing-asset register
    states it: a subject of asset class ``C`` replaces every register entry that names ``C``, and
    such an entry is, in the reference, the subject of the entry's own asset class -- an envelope
    element's ``envelope_<element>`` subject, a device's component (which may carry the same name
    as the plan's new one: a new ``PVSystem`` replaces the reference's ``PVSystem``). Nothing is
    inferred beyond it: a register entry the reference holds no subject for names none.

    The translator writes the result into the mapping report (``replaces_subjects``) and its
    economics stage record, from where the staged command reads it.
    """

    @staticmethod
    def derive(
        measure_subjects: Mapping[str, ComponentType],
        register: Optional[ExistingAssetRegister],
        reference_subjects: Mapping[str, ComponentType],
    ) -> Dict[str, List[str]]:
        """Each measure subject -> the reference subjects it replaces, sorted.

        Args:
            measure_subjects: The subjects a measure created -> their asset class.
            register: The existing-asset register of the calculation the subjects belong to.
            reference_subjects: The do-nothing reference's subjects -> their asset class.

        Returns:
            One entry per measure subject, an empty list for one that replaces nothing.
        """
        assets = list(register.assets) if register is not None else []
        replaced: Dict[str, List[str]] = {}
        for subject, asset_class in sorted(measure_subjects.items()):
            names = {
                name
                for asset in assets
                if asset_class in asset.replaced_by_asset_classes
                for name, reference_class in reference_subjects.items()
                if reference_class is asset.asset_class
            }
            replaced[subject] = sorted(names)
        return replaced

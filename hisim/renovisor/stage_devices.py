"""Which heat generator, battery and solar arrays a translated stage has, so that a later stage can be compared with it.

Every stage of a plan is translated from a request of its own and compared with the building, never with the stage before.
So two stages can put two different devices under one component name and asset class: an air-source heat pump in stage 1 and
a ground-source heat pump in stage 2 (both `heating-HeatPump` of class `HEAT_PUMP`), a 5 kWh battery with 2,500 W in stage 1
and with 5,000 W in stage 2 (`battery-battery-Battery` of class `BATTERY`), or two solar arrays on different shares of one
roof face. The stage's `EconomicsStageRecord` therefore says which device each one is, and
`python -m hisim.economics staged` tells a kept device from an exchanged one by it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, Dict, Mapping, Optional, Sequence

from hisim.economics.solar_faces import SolarFaceRecords
from hisim.economics.staged_record import BatteryDevice, HeatGeneratorDevice, PvArrayDevice, StageDevice
from hisim.renovisor.economics_assets import DeviceAssets
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.pv_arrays import PvInstallation
from hisim.renovisor.request import House, Measure
from hisim.renovisor.whitelist import TranslatorError

if TYPE_CHECKING:
    from hisim.renovisor.economics import RealizedTwin


class StageDeviceRecords:
    """Says which device each heat generator, battery and solar array of one translated calculation is."""

    HEATING_MEASURE: ClassVar[str] = "heating_system"
    HEATING_TYPE: ClassVar[str] = "type_of_system"

    #: What a battery is refused with that the energy system or its prices do not know.
    UNKNOWN_BATTERY_MESSAGE: ClassVar[str] = (
        "the house has a battery, and {component} has no {missing}, so the economics stage record cannot say which battery it is"
    )

    @classmethod
    def generator_type(cls, document: Mapping[str, Any], occurrences: Sequence[Measure], house: House) -> str:
        """Return the type of the heat generator after the plan, as the request spells it.

        The house model writes some types as another one it can simulate, `electric_storage_heater` as `electric_heating`.
        The two are different purchases, so the request's word counts.

        Args:
            document: The request.
            occurrences: The measures of the plan the translation acts on.
            house: The renovated house, whose type stands where the request states none.
        """
        stated = (document[InventoryPaths.ROOT].get("already_performed_measures") or {}).get(cls.HEATING_MEASURE)
        planned = next((measure.options for measure in occurrences if measure.id == cls.HEATING_MEASURE), None)
        options = planned if planned is not None else stated if isinstance(stated, Mapping) else {}
        return str(options.get(cls.HEATING_TYPE) or house.heating.type_of_system.value)

    @classmethod
    def battery(cls, house: House, plan_twin: "RealizedTwin", purchased_sizes: Mapping[str, float]) -> Optional[BatteryDevice]:
        """Return the battery's rated capacity and its power, or None when the house has no battery.

        The energy system holds the usable capacity. Of a battery that states its state of health, the rated one is the size
        it is priced at. Example: 10 kWh at 80 % is simulated with 8 kWh and is a battery of 10 kWh.

        Args:
            house: The renovated house.
            plan_twin: The energy system of the stage.
            purchased_sizes: The size a part is priced at where it is not the simulated one, by component.

        Raises:
            TranslatorError: If the energy system lacks the battery of the house, or the prices lack its rated capacity.
        """
        if house.battery is None:
            return None
        component = DeviceAssets.of_measure("battery_system").component
        config = next((config for name, _class_name, config in plan_twin.components if name == component), None)
        if config is None:
            raise TranslatorError(cls.UNKNOWN_BATTERY_MESSAGE.format(component=component, missing="component in the energy system"))
        has_faded = house.battery.state_of_health_in_percent is not None
        rated_capacity_in_kwh = purchased_sizes.get(component) if has_faded else config.custom_battery_capacity_generic_in_kilowatt_hour
        if rated_capacity_in_kwh is None:
            raise TranslatorError(cls.UNKNOWN_BATTERY_MESSAGE.format(component=component, missing="rated capacity it is priced at"))
        return BatteryDevice(capacity_in_kwh=rated_capacity_in_kwh, power_in_watt=config.custom_pv_inverter_power_generic_in_watt)

    @staticmethod
    def arrays(installation: PvInstallation) -> Dict[str, PvArrayDevice]:
        """Return the face record of every solar array the house has after the plan, by component."""
        return {array.component: PvArrayDevice(SolarFaceRecords.stated(array.record)) for array in installation.after}

    @classmethod
    def of_stage(
        cls, document: Mapping[str, Any], occurrences: Sequence[Measure], house: House, plan_twin: "RealizedTwin", *,
        generator_component: str, purchased_sizes: Mapping[str, float], installation: PvInstallation,
    ) -> Dict[str, StageDevice]:
        """Return the devices of one stage by component, which is the name of their cost subject.

        Args:
            document: The request.
            occurrences: The measures of the plan the translation acts on.
            house: The renovated house.
            plan_twin: The energy system of the stage.
            generator_component: The component of the space-heating generator.
            purchased_sizes: The size a part is priced at where it is not the simulated one, by component.
            installation: The solar arrays before and after the plan.
        """
        generator = HeatGeneratorDevice(cls.generator_type(document, occurrences, house))
        devices: Dict[str, StageDevice] = {generator_component: generator, **cls.arrays(installation)}
        battery = cls.battery(house, plan_twin, purchased_sizes)
        if battery is not None:
            devices[DeviceAssets.of_measure("battery_system").component] = battery
        return devices

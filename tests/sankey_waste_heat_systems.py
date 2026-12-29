"""Synthetic Sankey test systems with waste heat to the rooms: three RenoVisor houses and a summer week without space heating."""

from __future__ import annotations

import dataclasses
from typing import Callable, List, Mapping, Tuple

from hisim.postprocessing.energy_balance.figure import SankeyInputs

#: One edge of a view: source, target, kWh, carrier, edge kind, port label.
Edge = Tuple[str, str, float, str | None, str, str]
InputsBuilder = Callable[[Mapping[str, str], List[Edge]], SankeyInputs]


def worked_example_dhw_waste_heat(build: InputsBuilder) -> SankeyInputs:
    """Return the RenoVisor worked example (HP + PV + buffer + HDS + DHW tank) with waste heat to rooms."""
    kinds = {
        "sun": "boundary", "grid import": "boundary", "grid export": "boundary", "ambient heat source": "boundary",
        "outdoors": "boundary", "taps": "boundary", "body heat": "boundary",
        "PV": "component", "PV · Loss": "loss", "Meter": "meter", "HeatPump": "component", "HeatPump · Loss": "loss",
        "Buffer": "component", "Buffer · Loss": "loss", "Buffer · stored": "storage", "HDS": "component",
        "DHWStorage": "component", "DHWStorage · Loss": "loss", "DHWStorage · stored": "storage",
        "Building": "component", "Building · Opaque": "loss", "Building · Vent": "loss", "Building · Solar": "boundary",
        "Household": "component", "Household · Rest": "loss",
    }
    edges: List[Edge] = [
        ("sun", "PV", 350.0, "solar", "boundary", "PV.Sun"),
        ("PV", "PV · Loss", 284.3, "solar", "loss", "PV.Loss"),
        ("PV · Loss", "outdoors", 284.3, "solar", "loss", "PV.Loss"),
        ("PV", "Meter", 61.2, "electricity", "metered", "PV.ElectricityOutput"),
        ("PV", "Building", 4.5, "room_heat", "transfer", "Building.HeatToHeatedZoneInWattFromPV"),
        ("grid import", "Meter", 240.0, "electricity", "meter_boundary", "Meter.ElectricityFromGridInWatt"),
        ("Meter", "grid export", 3.3, "electricity", "meter_boundary", "Meter.ElectricityToGridInWatt"),
        ("Meter", "HeatPump", 217.0, "electricity", "metered", "HeatPump.ElectricalInputPowerSH"),
        ("Meter", "HeatPump", 22.4, "electricity", "metered", "HeatPump.ElectricalInputPowerDHW"),
        ("ambient heat source", "HeatPump", 565.2, "ambient_heat", "boundary", "HeatPump.Ambient"),
        ("HeatPump", "Buffer", 743.0, "space_heating_heat", "transfer", "Buffer.loop"),
        ("Buffer", "HeatPump", 2.3, "cooling", "transfer", "HeatPump.defrost"),
        ("HeatPump", "DHWStorage", 63.9, "domestic_hot_water_heat", "transfer", "DHWStorage.loop"),
        ("Buffer", "HDS", 718.3, "space_heating_heat", "transfer", "HDS.loop"),
        ("Buffer", "Building", 22.0, "room_heat", "transfer", "Building.HeatToHeatedZoneInWattFromBuffer"),
        ("Buffer", "Buffer · stored", 0.4, "space_heating_heat", "storage", "Buffer.Stored"),
        ("HDS", "Building", 718.3, "space_heating_heat", "transfer", "Building.HeatReceivedInWatt"),
        ("DHWStorage", "taps", 60.0, "domestic_hot_water_heat", "boundary", "DHWStorage.Taps"),
        ("DHWStorage", "Building", 2.0, "room_heat", "transfer", "Building.HeatToHeatedZoneInWattFromDHWStorage"),
        ("DHWStorage", "DHWStorage · Loss", 1.9, "domestic_hot_water_heat", "loss", "DHWStorage.StandbyLoss"),
        ("Meter", "Household", 58.5, "electricity", "metered", "Household.ElectricalPowerConsumption"),
        ("body heat", "Household", 32.4, "room_heat", "boundary", "Household.BodyHeat"),
        ("Household", "Building", 32.4, "room_heat", "transfer", "Building.HeatingByResidents"),
        ("Household", "Building", 53.4, "room_heat", "transfer", "Building.HeatingByDevices"),
        ("Household", "Household · Rest", 5.1, "electricity", "loss", "Household.Rest"),
        ("Building · Solar", "Building", 40.0, "solar", "boundary", "Building.SolarGain"),
        ("Building", "Building · Opaque", 672.6, "room_heat", "loss", "Building.Opaque"),
        ("Building", "Building · Vent", 200.0, "room_heat", "loss", "Building.Vent"),
    ]
    return build(kinds, edges)


def electric_heating_pv_solar_battery_waste_heat(build: InputsBuilder) -> SankeyInputs:
    """Return electric heating + PV + solar collector + battery with PV/DHW/battery waste heat to rooms."""
    kinds = {
        "sun": "boundary", "grid import": "boundary", "grid export": "boundary",
        "outdoors": "boundary", "taps": "boundary", "body heat": "boundary",
        "PV": "component", "PV · Loss": "loss", "Meter": "meter", "ElectricHeating": "component",
        "DHWStorage": "component", "DHWStorage · Loss": "loss", "SolarCollector": "component", "SolarCollector · Loss": "loss",
        "Building": "component", "Building · Opaque": "loss", "Building · Vent": "loss", "Building · Solar": "boundary",
        "Household": "component", "Household · Rest": "loss",
        "Battery": "component", "Battery · stored": "storage", "Battery · Loss": "loss",
    }
    edges: List[Edge] = [
        ("sun", "PV", 500.0, "solar", "boundary", "PV.Sun"),
        ("PV", "PV · Loss", 390.6, "solar", "loss", "PV.Loss"),
        ("PV · Loss", "outdoors", 390.6, "solar", "loss", "PV.Loss"),
        ("PV", "Meter", 102.0, "electricity", "metered", "PV.ElectricityOutput"),
        ("PV", "Building", 7.4, "room_heat", "transfer", "Building.HeatToHeatedZoneInWattFromPV"),
        ("grid import", "Meter", 1148.4, "electricity", "meter_boundary", "Meter.ElectricityFromGridInWatt"),
        ("Meter", "grid export", 12.0, "electricity", "meter_boundary", "Meter.ElectricityToGridInWatt"),
        ("Meter", "ElectricHeating", 1115.7, "electricity", "metered", "ElectricHeating.ElectricOutputShPower"),
        ("Meter", "ElectricHeating", 60.0, "electricity", "metered", "ElectricHeating.ElectricOutputDhwPower"),
        ("Meter", "SolarCollector", 1.5, "electricity", "metered", "SolarCollector.PumpElectricity"),
        ("sun", "SolarCollector", 30.0, "solar", "boundary", "SolarCollector.Sun"),
        ("SolarCollector", "SolarCollector · Loss", 20.5, "solar", "loss", "SolarCollector.Loss"),
        ("SolarCollector", "DHWStorage", 11.0, "domestic_hot_water_heat", "transfer", "SolarCollector.HeatOut"),
        ("ElectricHeating", "Building", 1115.7, "space_heating_heat", "transfer", "Building.HeatReceivedInWatt"),
        ("ElectricHeating", "DHWStorage", 60.0, "domestic_hot_water_heat", "transfer", "DHWStorage.loop"),
        ("DHWStorage", "taps", 62.0, "domestic_hot_water_heat", "boundary", "DHWStorage.Taps"),
        ("DHWStorage", "DHWStorage · Loss", 4.4, "domestic_hot_water_heat", "loss", "DHWStorage.StandbyLoss"),
        ("DHWStorage", "Building", 4.6, "room_heat", "transfer", "Building.HeatToHeatedZoneInWattFromDHWStorage"),
        ("Meter", "Household", 58.5, "electricity", "metered", "Household.ElectricalPowerConsumption"),
        ("body heat", "Household", 32.4, "room_heat", "boundary", "Household.BodyHeat"),
        ("Household", "Building", 32.4, "room_heat", "transfer", "Building.HeatingByResidents"),
        ("Household", "Building", 53.4, "room_heat", "transfer", "Building.HeatingByDevices"),
        ("Household", "Household · Rest", 5.1, "electricity", "loss", "Household.Rest"),
        ("Meter", "Battery", 38.6, "electricity", "metered", "Battery.ChargingPower"),
        ("Battery", "Meter", 35.9, "electricity", "metered", "Battery.DischargingPower"),
        ("Battery", "Building", 1.1, "room_heat", "transfer", "Building.HeatToHeatedZoneInWattFromBattery"),
        ("Battery", "Battery · Loss", 1.0, "electricity", "loss", "Battery.InverterLossInWatt"),
        ("Battery", "Battery · stored", 0.6, "electricity", "storage", "Battery.Stored"),
        ("Building · Solar", "Building", 40.0, "solar", "boundary", "Building.SolarGain"),
        ("Building", "Building · Opaque", 954.6, "room_heat", "loss", "Building.Opaque"),
        ("Building", "Building · Vent", 300.0, "room_heat", "loss", "Building.Vent"),
    ]
    return build(kinds, edges)


def district_heating_pv_solar_battery_undeclared_hds(build: InputsBuilder) -> SankeyInputs:
    """Return district heating + PV + solar collector + battery; the heat distribution declares no ports and lacks 3.5 kWh."""
    kinds = {
        "sun": "boundary", "grid import": "boundary", "grid export": "boundary",
        "outdoors": "boundary", "taps": "boundary", "body heat": "boundary", "dh supply": "boundary",
        "DHMeter": "meter", "DHSubstation": "component", "undeclared: HDS": "undeclared",
        "PV": "component", "PV · Loss": "loss", "Meter": "meter",
        "DHWStorage": "component", "DHWStorage · Loss": "loss", "SolarCollector": "component", "SolarCollector · Loss": "loss",
        "Building": "component", "Building · Opaque": "loss", "Building · Vent": "loss", "Building · Solar": "boundary",
        "Household": "component", "Household · Rest": "loss",
        "Battery": "component", "Battery · stored": "storage", "Battery · Loss": "loss",
    }
    edges: List[Edge] = [
        ("dh supply", "DHMeter", 1183.2, "district_heat", "meter_boundary", "DHMeter.Supply"),
        ("DHMeter", "DHSubstation", 1115.2, "district_heat", "metered", "DHSubstation.ThermalOutputShEnergy"),
        ("DHMeter", "DHSubstation", 68.0, "district_heat", "metered", "DHSubstation.ThermalOutputDhwEnergy"),
        ("DHSubstation", "undeclared: HDS", 1115.2, "space_heating_heat", "transfer", "HDS.loop"),
        ("undeclared: HDS", "Building", 1111.7, "space_heating_heat", "transfer", "Building.HeatReceivedInWatt"),
        ("DHSubstation", "DHWStorage", 68.0, "domestic_hot_water_heat", "transfer", "DHWStorage.loop"),
        ("sun", "SolarCollector", 30.0, "solar", "boundary", "SolarCollector.Sun"),
        ("SolarCollector", "SolarCollector · Loss", 20.5, "solar", "loss", "SolarCollector.Loss"),
        ("SolarCollector", "DHWStorage", 11.0, "domestic_hot_water_heat", "transfer", "SolarCollector.HeatOut"),
        ("Meter", "SolarCollector", 1.5, "electricity", "metered", "SolarCollector.PumpElectricity"),
        ("DHWStorage", "taps", 70.0, "domestic_hot_water_heat", "boundary", "DHWStorage.Taps"),
        ("DHWStorage", "DHWStorage · Loss", 4.4, "domestic_hot_water_heat", "loss", "DHWStorage.StandbyLoss"),
        ("DHWStorage", "Building", 4.6, "room_heat", "transfer", "Building.HeatToHeatedZoneInWattFromDHWStorage"),
        ("sun", "PV", 500.0, "solar", "boundary", "PV.Sun"),
        ("PV", "PV · Loss", 390.6, "solar", "loss", "PV.Loss"),
        ("PV · Loss", "outdoors", 390.6, "solar", "loss", "PV.Loss"),
        ("PV", "Meter", 102.0, "electricity", "metered", "PV.ElectricityOutput"),
        ("PV", "Building", 7.4, "room_heat", "transfer", "Building.HeatToHeatedZoneInWattFromPV"),
        ("grid import", "Meter", 20.0, "electricity", "meter_boundary", "Meter.ElectricityFromGridInWatt"),
        ("Meter", "grid export", 59.3, "electricity", "meter_boundary", "Meter.ElectricityToGridInWatt"),
        ("Meter", "Household", 58.5, "electricity", "metered", "Household.ElectricalPowerConsumption"),
        ("body heat", "Household", 32.4, "room_heat", "boundary", "Household.BodyHeat"),
        ("Household", "Building", 32.4, "room_heat", "transfer", "Building.HeatingByResidents"),
        ("Household", "Building", 53.4, "room_heat", "transfer", "Building.HeatingByDevices"),
        ("Household", "Household · Rest", 5.1, "electricity", "loss", "Household.Rest"),
        ("Meter", "Battery", 38.6, "electricity", "metered", "Battery.ChargingPower"),
        ("Battery", "Meter", 35.9, "electricity", "metered", "Battery.DischargingPower"),
        ("Battery", "Building", 1.1, "room_heat", "transfer", "Building.HeatToHeatedZoneInWattFromBattery"),
        ("Battery", "Battery · Loss", 1.0, "electricity", "loss", "Battery.InverterLossInWatt"),
        ("Battery", "Battery · stored", 0.6, "electricity", "storage", "Battery.Stored"),
        ("Building · Solar", "Building", 40.0, "solar", "boundary", "Building.SolarGain"),
        ("Building", "Building · Opaque", 950.6, "room_heat", "loss", "Building.Opaque"),
        ("Building", "Building · Vent", 300.0, "room_heat", "loss", "Building.Vent"),
    ]
    return build(kinds, edges)


def summer_house_with_heat_from_the_pipes(build: InputsBuilder, pipe_heat_kwh: float) -> SankeyInputs:
    """Return a July week without space heating, in which the water cooling down in the pipes gives the rooms the given energy.

    The household gives the rooms 87.3 kWh in two flows, of 57.9 and 29.4 kWh, and the sun shines in; the heat distribution takes
    nothing from any generator.
    The household and the PV system state their classes, which give their flows short names.
    """
    kinds = {
        "sun": "boundary", "grid import": "boundary", "grid export": "boundary", "outdoors": "boundary", "body heat": "boundary",
        "Building": "component", "Building · Vent": "loss", "Building · Airing": "loss", "Building · Windows": "loss",
        "Building · Opaque": "loss", "Building · Gains": "loss", "Building · Sky": "loss", "Building · stored": "storage",
        "HDS": "component", "HDS · stored": "storage", "Household": "component", "Household · Rest": "loss", "Meter": "meter",
        "PV": "component", "PV · Loss": "loss", "Battery": "component", "Battery · stored": "storage", "Battery · Loss": "loss",
    }
    edges: List[Edge] = [
        ("sun", "Building", 133.9, "solar", "boundary", "Building.SolarGainThroughWindows"),
        ("sun", "Building", 65.0, "solar", "boundary", "Building.SolarGainThroughOpaqueElementsInWatt"),
        ("Building", "Building · Vent", 26.4, "room_heat", "loss", "Building.VentilationLossInWatt"),
        ("Building", "Building · Airing", 142.1 + pipe_heat_kwh, "room_heat", "loss", "Building.AiringLossInWatt"),
        ("Building", "Building · Windows", 18.7, "room_heat", "loss", "Building.TransmissionLossWindowsAndDoorsInWatt"),
        ("Building", "Building · Opaque", 64.4, "room_heat", "loss", "Building.TransmissionLossOpaqueInWatt"),
        ("Building", "Building · Gains", 1.6, "room_heat", "loss", "Building.GainsLostThroughWindowsInWatt"),
        ("Building", "Building · Sky", 32.3, "room_heat", "loss", "Building.SkyRadiationLossInWatt"),
        ("Building", "Building · stored", 0.7, "room_heat", "storage", "Building.ThermalMassStoredEnergyIncreaseInWattHour"),
        ("HDS · stored", "HDS", pipe_heat_kwh, "space_heating_heat", "storage", "HDS.ThermalEnergyIncreaseInPipeWater"),
        ("HDS", "Building", pipe_heat_kwh, "space_heating_heat", "transfer", "Building.HeatReceivedInWatt"),
        ("Household", "Building", 29.4, "room_heat", "transfer", "Building.HeatingByResidents"),
        ("Household", "Building", 57.9, "room_heat", "transfer", "Building.HeatingByDevices"),
        ("Meter", "Household", 64.6, "electricity", "metered", "Household.ElectricalPowerConsumption"),
        ("body heat", "Household", 29.4, "room_heat", "boundary", "Household.BodyHeatToBuildingInWatt"),
        ("Household", "Household · Rest", 6.7, "electricity", "loss", "Household.ApplianceElectricityNotReleasedIndoorsInWatt"),
        ("sun", "PV", 839.7, "solar", "boundary", "PV.SolarPowerOnModulesInWatt"),
        ("PV", "Meter", 809.9, "electricity", "metered", "PV.ElectricityOutput"),
        ("PV", "PV · Loss", 29.8, "electricity", "loss", "PV.HeatLossInWatt"),
        ("grid import", "Meter", 0.1, "electricity", "meter_boundary", "Meter.ElectricityFromGridInWatt"),
        ("Meter", "grid export", 734.0, "electricity", "meter_boundary", "Meter.ElectricityToGridInWatt"),
        ("Meter", "Battery", 29.8, "electricity", "metered", "Battery.ChargingPower"),
        ("Battery", "Meter", 18.4, "electricity", "metered", "Battery.DischargingPower"),
        ("Battery", "Battery · stored", 6.8, "electricity", "storage", "Battery.StoredEnergyIncreaseInWattHour"),
        ("Battery", "Battery · Loss", 4.6, "electricity", "loss", "Battery.HeatLossInWatt"),
    ]
    return dataclasses.replace(build(kinds, edges), class_of={"Household": "LpgHousehold", "PV": "PVSystem"})

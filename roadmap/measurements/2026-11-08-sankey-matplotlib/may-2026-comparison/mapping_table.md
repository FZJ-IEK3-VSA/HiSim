| Flow (today's link label) | May 2026 column(s) / KPI and how it was computed |
|---|---|
| Building.SolarGainThroughWindows (sun -> Building) | Building - SolarGainThroughWindows [W], integrated |
| Building.ThermalMassStoredEnergyIncreaseInWattHour (Building · stored -> Building) | derived: C_m (5.555 kWh/K, old BuildingInformation) x (last - first Building - TemperatureMeanThermalMass) |
| Building.HeatReceivedInWatt (HeatDistributionSystem -> Building) | HeatDistributionSystem - ThermalPowerDelivered [W], integrated (the building's input) |
| Building.HeatingByResidents (UTSPConnector -> Building) | UTSPConnector - HeatingByResidents [W], integrated |
| Building.HeatingByDevices (UTSPConnector -> Building) | UTSPConnector - HeatingByDevices [W], integrated |
| UTSPConnector.ElectricalPowerConsumption (ElectricityMeter -> UTSPConnector) | UTSPConnector - ElectricalPowerConsumption [W], integrated |
| UTSPConnector.BodyHeatToBuildingInWatt (residents' body heat -> UTSPConnector) | same series as UTSPConnector - HeatingByResidents (May 2026 had no separate body-heat port) |
| PVSystem.ElectricityOutput (PVSystem -> ElectricityMeter) | PVSystem - ElectricityOutput [W], integrated, signed (26,328.5 kWh day output minus 10.1 kWh night draw) |
| ElectricityMeter.ElectricityFromGridInWatt (grid import -> ElectricityMeter) | ElectricityMeter - ElectricityFromGridInWatt [W], integrated |
| ElectricityMeter.ElectricityToGridInWatt (ElectricityMeter -> grid export) | ElectricityMeter - ElectricityToGridInWatt [W], integrated |
| MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH (ElectricityMeter -> MoreAdvancedHeatPumpHPLib) | MoreAdvancedHeatPumpHPLib - ElectricalInputPowerSH [W], integrated |
| MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW (ElectricityMeter -> MoreAdvancedHeatPumpHPLib) | MoreAdvancedHeatPumpHPLib - ElectricalInputPowerDHW [W], integrated |
| MoreAdvancedHeatPumpHPLib.ThermalPowerInputFromEnvironment (ambient heat source -> MoreAdvancedHeatPumpHPLib) | MoreAdvancedHeatPumpHPLib - ThermalPowerInputFromEnvironment [W], integrated |
| SimpleHotWaterStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputSH (MoreAdvancedHeatPumpHPLib -> SimpleHotWaterStorage) | receiving end: SimpleHotWaterStorage - ThermalPowerFromHeatGenerator [W], integrated (the heat pump's ThermalOutputPowerSH says 13,194.4 kWh) |
| DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW (MoreAdvancedHeatPumpHPLib -> DHWStorage) | receiving end: DHWStorage - ThermalPowerFromHeatGenerator [W], integrated (the heat pump's ThermalOutputPowerDHW says 4,239.4 kWh) |
| SimpleHotWaterStorage.ThermalEnergyIncreaseInStorage (SimpleHotWaterStorage · stored -> SimpleHotWaterStorage) | SimpleHotWaterStorage - ThermalEnergyInStorage [Wh], last minus first value |
| SimpleHotWaterStorage.StandbyHeatLoss (SimpleHotWaterStorage -> SimpleHotWaterStorage · StandbyHeatLoss) | SimpleHotWaterStorage - StandbyHeatLoss [W], integrated |
| HeatDistributionSystem.loop HeatDistributionSystem.WaterMassFlowHDS (SimpleHotWaterStorage -> HeatDistributionSystem) | sending end: SimpleHotWaterStorage - ThermalPowerConsumptionHeatDistribution [W], integrated, signed (12,454.6 out, 31.0 back) |
| DHWStorage.ThermalEnergyIncreaseInStorage (DHWStorage · stored -> DHWStorage) | DHWStorage - ThermalEnergyInStorage [Wh], last minus first value |
| DHWStorage.StandbyHeatLoss (DHWStorage -> DHWStorage · StandbyHeatLoss) | DHWStorage - StandbyHeatLoss [W], integrated |
| DHWStorage.ThermalPowerConsumptionDHW (DHWStorage -> hot water drawn at the taps) | DHWStorage - ThermalPowerConsumptionDHW [W], integrated |
| Battery.ChargingPower (ElectricityMeter -> Battery) | Battery - ChargingPower [W], integrated |
| Battery.DischargingPower (Battery -> ElectricityMeter) | Battery - DischargingPower [W], integrated (sign flipped) |
| Battery.StoredEnergyIncreaseInWattHour (Battery · stored -> Battery) | derived: 22.27 kWh x (last - first Battery - StateOfCharge) |
| Battery.InverterLossInWatt (Battery -> Battery · InverterLossInWatt) | derived: sum(AcBatteryPowerUsed - DcBatteryPowerUsed) while charging + sum(|Dc| - |Ac|) while discharging |
| Battery.CellLossInWatt (Battery -> Battery · CellLossInWatt) | derived: DC energy in - DC energy out - stored change |
| Building.TransmissionLossOpaqueInWatt, ...WindowsAndDoors, VentilationLossInWatt, GainsLostThroughWindowsInWatt | **not output in May 2026.** Drawn as the building's unaccounted loss = heat to the rooms + solar gains + internal gains + released thermal-mass heat (18,567.9 kWh). |
| UTSPConnector.ApplianceElectricityNotReleasedIndoorsInWatt | **not output in May 2026.** Drawn as the household's unaccounted loss: electricity + body heat - appliance heat - body heat to the building (1,771.8 kWh). |
| (unmet hot water, today a KPI and a red stub) | **not modelled in May 2026.** Proxy only: DHWStorage - WaterMeanTemperatureInStorage min 28.6 °C, 116 h below 40 °C. |
| (unaccounted losses, grey dashed) heat pump link gaps, buffer, heat distribution, hot-water tank | in - out - stored change of the drawn flows of that component: 83.5, 385.6, 10.0 and 948.9 kWh. The May 2026 outputs do not close there. No unaccounted gains occurred. |
| PVSystem.SolarPowerOnModulesInWatt, ModuleAndInverterLossInWatt | not output in May 2026; cut from both diagrams (today's family style), so not compared. |

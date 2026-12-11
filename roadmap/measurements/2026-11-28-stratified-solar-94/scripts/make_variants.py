"""Copy each translated energy-system file to systems/<case>_mixed and systems/<case>_strat.

The stratified copy swaps the DHW cylinder's class to the prototype (N = 5, sub-steps of at most 60 s) and
rewires the collector's inlet sensor and the solar controller to the lower pocket, as the prototype's
hp_strat_fix60_plr.energy_system.yaml does. Nothing else changes.
"""
import glob
import sys
from pathlib import Path

ROOT = Path("WORK_DIR/stratified-solar-94")

COLLECTOR_OLD = """      - Weather
      - SolarThermalSystemController
      - DHWStorage
"""
COLLECTOR_NEW = """      - Weather
      - SolarThermalSystemController
      - input: TemperatureCollectorInletDegC
        from: DHWStorage.StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius
      - input: TemperatureCollectorInletAtStartOfStepInCelsius
        from: DHWStorage.LowerSensorWaterTemperatureAtStartOfStepInCelsius
      - input: WaterMassFlowInput
        from: DHWStorage.WaterMassFlowRateToSecondaryHeatGenerator
"""
CONTROLLER_OLD = """    class: hisim.components.solar_thermal_system.SolarThermalSystemController
    preset: standard
    inputs:
      - SolarThermalSystem
      - DHWStorage
"""
CONTROLLER_NEW = """    class: hisim.components.solar_thermal_system.SolarThermalSystemController
    preset: standard
    inputs:
      - SolarThermalSystem
      - input: StorageTemperatureAtStartOfStepInCelsius
        from: DHWStorage.LowerSensorWaterTemperatureAtStartOfStepInCelsius
      - input: StorageTemperatureAtEndOfStepInCelsius
        from: DHWStorage.LowerSensorWaterTemperatureAtEndOfStepInCelsius
"""
STORAGE_OLD = """    class: hisim.components.simple_water_storage.SimpleDHWStorage
    preset: standard
"""
STORAGE_NEW = """    class: hisim.components.stratified_dhw_storage.storage.StratifiedDHWStorage
    preset: standard
    config:
      number_of_layers: 5
      substeps_enabled: true
      longest_substep_in_seconds: 60.0
"""


def replace_once(text, old, new, what):
    """Replace exactly one occurrence of old, else fail."""
    if text.count(old) != 1:
        sys.exit(f"{what}: found {text.count(old)} times")
    return text.replace(old, new)


for case_dir in sorted((ROOT / "translated").iterdir()):
    case = case_dir.name
    source = Path(glob.glob(str(case_dir / "renovisor_*.energy_system.yaml"))[0])
    text = source.read_text()
    (ROOT / "systems" / f"{case}_mixed.energy_system.yaml").write_text(text)
    strat = replace_once(text, STORAGE_OLD, STORAGE_NEW, f"{case} storage")
    if "SolarThermalSystem:" in text:
        strat = replace_once(strat, COLLECTOR_OLD, COLLECTOR_NEW, f"{case} collector")
        strat = replace_once(strat, CONTROLLER_OLD, CONTROLLER_NEW, f"{case} controller")
    strat = strat.replace(f"name: {source.stem.replace('.energy_system', '')}", f"name: {source.stem.replace('.energy_system', '')}_strat", 1)
    (ROOT / "systems" / f"{case}_strat.energy_system.yaml").write_text(strat)
    print(case, source.name)

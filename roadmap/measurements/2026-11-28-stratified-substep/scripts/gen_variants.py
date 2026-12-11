"""Write the energy-system variants (mixed / stratified) and the simulation parameter files."""
import pathlib

WT = pathlib.Path("WORKTREE")
OUT = pathlib.Path("WORK_DIR/stratified-substep")

SOLAR_OLD = """      - Weather
      - SolarThermalSystemController
      - DHWStorage
  SolarThermalSystemController:
    class: hisim.components.solar_thermal_system.SolarThermalSystemController
    preset: standard
    inputs:
      - SolarThermalSystem
      - DHWStorage
  DHWStorage:
    class: hisim.components.simple_water_storage.SimpleDHWStorage
    preset: standard
"""
SOLAR_NEW = """      - Weather
      - SolarThermalSystemController
      - input: TemperatureCollectorInletDegC
        from: DHWStorage.StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius
      - input: TemperatureCollectorInletAtStartOfStepInCelsius
        from: DHWStorage.LowerSensorWaterTemperatureAtStartOfStepInCelsius
      - input: WaterMassFlowInput
        from: DHWStorage.WaterMassFlowRateToSecondaryHeatGenerator
  SolarThermalSystemController:
    class: hisim.components.solar_thermal_system.SolarThermalSystemController
    preset: standard
    inputs:
      - SolarThermalSystem
      - input: StorageTemperatureAtStartOfStepInCelsius
        from: DHWStorage.LowerSensorWaterTemperatureAtStartOfStepInCelsius
      - input: StorageTemperatureAtEndOfStepInCelsius
        from: DHWStorage.LowerSensorWaterTemperatureAtEndOfStepInCelsius
  DHWStorage:
    class: hisim.components.stratified_dhw_storage.storage.StratifiedDHWStorage
    preset: standard
    config:
      number_of_layers: 5
      substeps_enabled: {substeps}
"""

for twin, short in (("household_heatpump_solar_thermal_building_sizer", "hp"), ("household_gas_solar_thermal_building_sizer", "gas")):
    text = (WT / "energy_systems" / f"{twin}.energy_system.yaml").read_text()
    text = text.replace("# yaml-language-server: $schema=../hisim/energy_system_v3.schema.json\n", "")
    assert SOLAR_OLD in text
    (OUT / "systems" / f"{short}_mixed.energy_system.yaml").write_text(text)
    for substeps in ("true", "false"):
        name = f"{short}_strat_{'sub' if substeps == 'true' else 'single'}"
        (OUT / "systems" / f"{name}.energy_system.yaml").write_text(
            text.replace(SOLAR_OLD, SOLAR_NEW.format(substeps=substeps)).replace(f"name: {twin}", f"name: {twin}_{name}")
        )

PERIODS = {
    "twoweeks": ("2021-01-08T00:00:00", "2021-01-22T00:00:00"),
    "year": ("2021-01-01T00:00:00", "2022-01-01T00:00:00"),
    "jan": ("2021-01-11T00:00:00", "2021-01-25T00:00:00"),
    "jun": ("2021-06-07T00:00:00", "2021-06-21T00:00:00"),
}
for period, (start, end) in PERIODS.items():
    for seconds in (60, 900, 3600):
        (OUT / "params" / f"{period}_{seconds}s.simulation.yaml").write_text(
            f'start_date: "{start}"\nend_date: "{end}"\nseconds_per_timestep: {seconds}\ncountry: "DE"\nlogging_level: 3\npost_processing_options: []\n'
        )

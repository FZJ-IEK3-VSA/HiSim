//! The Python module `hisim_rust_solar_thermal_system_controller`: the solar thermal system's controller behind the twin contract of `hisim.rust_engine.twins`.

hisim_python_bridge::python_twin!(
    hisim_solar_thermal_system_controller::SolarThermalSystemControllerTwin,
    hisim_rust_solar_thermal_system_controller
);

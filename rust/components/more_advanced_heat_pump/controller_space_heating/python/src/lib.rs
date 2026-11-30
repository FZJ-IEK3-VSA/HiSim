//! The Python module `hisim_rust_heat_pump_controller_sh`: the space-heating controller twin behind the twin contract of
//! `hisim.rust_engine.twins`.

hisim_python_bridge::python_twin!(
    hisim_heat_pump_controller_sh::HeatPumpControllerShTwin,
    hisim_rust_heat_pump_controller_sh
);

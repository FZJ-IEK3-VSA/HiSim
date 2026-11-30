//! The Python module `hisim_rust_heat_pump_controller_dhw`: the hot-water controller twin behind the twin contract of
//! `hisim.rust_engine.twins`.

hisim_python_bridge::python_twin!(
    hisim_heat_pump_controller_dhw::HeatPumpControllerDhwTwin,
    hisim_rust_heat_pump_controller_dhw
);

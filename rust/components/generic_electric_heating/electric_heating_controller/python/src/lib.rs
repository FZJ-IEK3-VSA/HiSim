//! The Python module `hisim_rust_electric_heating_controller`: the direct electric heating's controller twin behind the twin contract of `hisim.rust_engine.twins`.

hisim_python_bridge::python_twin!(
    hisim_electric_heating_controller::ElectricHeatingControllerTwin,
    hisim_rust_electric_heating_controller
);

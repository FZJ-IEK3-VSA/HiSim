//! The Python module `hisim_rust_generic_boiler_controller`: the generic boiler's controller twin behind the twin
//! contract of `hisim.rust_engine.twins`.

hisim_python_bridge::python_twin!(
    hisim_generic_boiler_controller::GenericBoilerControllerTwin,
    hisim_rust_generic_boiler_controller
);

//! The Python module `hisim_rust_heat_distribution_controller`: the heat distribution controller twin behind the twin contract of `hisim.rust_engine.twins`.

hisim_python_bridge::python_twin!(
    hisim_heat_distribution_controller::HeatDistributionControllerTwin,
    hisim_rust_heat_distribution_controller
);

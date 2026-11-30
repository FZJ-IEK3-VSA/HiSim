//! The Python module `hisim_rust_district_heating_controller`: the district heating connection's controller twin behind the twin contract of `hisim.rust_engine.twins`.

hisim_python_bridge::python_twin!(
    hisim_district_heating_controller::DistrictHeatingControllerTwin,
    hisim_rust_district_heating_controller
);

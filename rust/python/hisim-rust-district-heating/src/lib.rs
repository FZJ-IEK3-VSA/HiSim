//! The Python module `hisim_rust_district_heating`: the district heating connection twin behind the twin contract of `hisim.rust_engine.twins`.

hisim_twin_py::python_twin!(hisim_district_heating::DistrictHeatingTwin, hisim_rust_district_heating);

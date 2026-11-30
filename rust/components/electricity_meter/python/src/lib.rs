//! The Python module `hisim_rust_electricity_meter`: the electricity meter twin behind the twin contract of
//! `hisim.rust_engine.twins`.

hisim_python_bridge::python_twin!(hisim_electricity_meter::ElectricityMeterTwin, hisim_rust_electricity_meter);

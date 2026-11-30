//! The Python module `hisim_rust_hot_water_storage`: the space-heating buffer twin behind the twin contract of
//! `hisim.rust_engine.twins`.

hisim_python_bridge::python_twin!(hisim_hot_water_storage::HotWaterStorageTwin, hisim_rust_hot_water_storage);

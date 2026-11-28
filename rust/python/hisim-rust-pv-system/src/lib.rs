//! The Python module `hisim_rust_pv_system`: the PV system twin behind the twin contract of `hisim.rust_engine.twins`.

hisim_twin_py::python_twin!(hisim_pv_system::PvSystemTwin, hisim_rust_pv_system);

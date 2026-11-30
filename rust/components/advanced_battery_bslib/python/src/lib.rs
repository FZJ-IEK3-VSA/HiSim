//! The Python module `hisim_rust_battery`: the battery twin behind the twin contract of `hisim.rust_engine.twins`.

hisim_python_bridge::python_twin!(hisim_battery::BatteryTwin, hisim_rust_battery);

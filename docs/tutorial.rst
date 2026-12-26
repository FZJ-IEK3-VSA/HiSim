.. _tutorial:

Executing a Building Simulation
-------------------------------
In ``ETHOS.HiSim`` a simulated house is described in an energy-system file, ``*.energy_system.yaml``. It names the building,
the technical equipment and everything else the simulation needs, such as the weather and the residents. The files that come
with HiSim are in the directory ``energy_systems``. A second file names the period, the time step and the results to write:
a ``*.simulation.yaml`` in ``simulation_parameters`` or a ``*.simulation.json`` in ``energy_systems/parameters``.


Run Simple Examples
-------------------
Two small examples show how a simulation works. Run them from the root of the repository:

.. code-block:: bash

    hisim energy-system run energy_systems/simple_system_setup_one.energy_system.yaml energy_systems/parameters/2021_15minutely_plots.simulation.json
    hisim energy-system run energy_systems/simple_system_setup_two.energy_system.yaml energy_systems/parameters/2021_15minutely_plots.simulation.json

The plots of a whole year are written into a new directory under ``energy_systems/results``.


Run the Basic Household
-----------------------
``basic_household.energy_system.yaml`` describes a complete household:

.. code-block:: bash

    hisim energy-system run energy_systems/basic_household.energy_system.yaml simulation_parameters/one_day_15min_export.simulation.yaml


The household has the following elements:

* Occupancy (Residents' Demands)
* Weather
* Photovoltaic System
* Building
* Heat Pump

Hence, photovoltaic modules and the heat pump are responsible to cover the electricity the thermal energy demands as best as possible. Under ``inputs`` each component names the components it reads. A bare name such as ``- Weather`` connects every input the component takes from the weather.

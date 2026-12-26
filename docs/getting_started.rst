:orphan:

Getting Started with HiSim
===========================

This guide walks you through installing ETHOS.HiSim, running a bundled
simulation example, and viewing the results.

Install HiSim
-------------

Clone the repository and install the package in editable mode::

    git clone https://github.com/FZJ-IEK3-VSA/HiSim.git
    cd HiSim
    python -m venv .venv
    source .venv/bin/activate   # On Windows: .venv\Scripts\activate
    pip install -e .

Run a Simple Simulation
-----------------------

HiSim ships with example houses in the :file:`energy_systems/` directory at
the repository root. The simplest one is
:file:`simple_system_setup_one.energy_system.yaml`, which sums two series of
random numbers. From the repository root, run::

    hisim energy-system run energy_systems/simple_system_setup_one.energy_system.yaml \
        energy_systems/parameters/2021_15minutely_plots.simulation.json

This writes line, carpet and monthly plots of a whole year into a new
directory under :file:`energy_systems/results/`.

A second toy example, :file:`simple_system_setup_two.energy_system.yaml`,
chains components through a transformer before summing.

Run a Real Household Example
----------------------------

:file:`basic_household.energy_system.yaml` describes a complete household with
occupancy load profiles, weather, a photovoltaic system, a building, and
a heat pump. Run it the same way::

    hisim energy-system run energy_systems/basic_household.energy_system.yaml \
        simulation_parameters/one_day_15min_export.simulation.yaml

Choose the Period and the Results
---------------------------------

The input separates the *energy system* (components and
connections, in :file:`energy_systems/*.energy_system.yaml`) from the
*simulation parameters* (time range and post-processing). Either spelling of
the parameters file is read, the YAML files in :file:`simulation_parameters/`
and the JSON files in :file:`energy_systems/parameters/`. For example, to run
the basic household with 15-minute timesteps and plotting enabled::

    hisim energy-system run energy_systems/basic_household.energy_system.yaml \
        energy_systems/parameters/2021_15minutely_plots.simulation.json

The pre-defined JSON simulation parameter files in :file:`energy_systems/parameters/`
include:

* :file:`2021_15minutely_plots.simulation.json` — 15-minute resolution with plots
* :file:`2021_minutely_plots.simulation.json` — 1-minute resolution with plots
* :file:`2021_15minutely_noplots.simulation.json` — 15-minute resolution with KPIs, costs and the outputs for comparing scenarios, no plots
* :file:`2021_hourly_report.simulation.json` — hourly resolution with full PDF report

View the Results
----------------

After a simulation completes, results are written to :file:`energy_systems/results/`,
in a new directory per run (for example
:file:`basic_household.energy_system_20210101_120000/`).
Depending on the post-processing options, this directory contains:

* Carpet plots and single-day line charts (PNG)
* Sankey energy-flow diagrams
* Monthly bar charts
* CSV exports of all time-series outputs
* A PDF summary report with component descriptions and key performance indicators

All result file names include the simulation start time to avoid
overwriting previous runs.

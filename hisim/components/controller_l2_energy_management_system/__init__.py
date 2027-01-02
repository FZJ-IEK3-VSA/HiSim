"""The energy manager: it offers solar surplus to the loads and the battery of a house and publishes the balance with the grid.

The package's modules:

- ``energy_manager.py`` -- the L2 controller, its configuration and the state it keeps between steps.
- ``grid_shares.py`` -- how the key figures split the grid import over the loads, calculated after the run.

``energy_manager`` imports ``grid_shares``, never the other way round.

This ``__init__`` re-exports ``EMSConfig``, ``EMSState`` and ``L2GenericEnergyManagementSystem``, so
``hisim.components.controller_l2_energy_management_system.L2GenericEnergyManagementSystem`` is the path an energy-system
file records. The small records the controller calculates with are imported from ``energy_manager``.
"""

from hisim.components.controller_l2_energy_management_system.energy_manager import EMSConfig, EMSState, L2GenericEnergyManagementSystem

__all__ = [
    "EMSConfig",
    "EMSState",
    "L2GenericEnergyManagementSystem",
]

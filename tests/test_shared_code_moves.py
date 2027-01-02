"""The shared-code move left no compatibility alias or shim module in the old paths.

``HeatDistributionSystemType`` and ``HeatingMode`` live in :mod:`hisim.loadtypes`; the remaining shared
types live in :mod:`hisim.components.shared`. No old component module exposes the moved names, and the
old standalone ``lpg_car_information`` and ``lpg_local_time`` modules are removed. The LPG helpers that moved on to
:mod:`hisim.lpg` and the subcomponents of the dual-circuit generators that moved to :mod:`hisim.subcomponents` left
nothing behind either, nor did ``PhysicsConfig``, which lives in :mod:`hisim.physics_constants`, nor the energy ports,
which live in :mod:`hisim.contracts.energy_ports`, nor the parts of the components that have a folder of their own, such as the
boiler's burner, which lives in :mod:`hisim.components.generic_boiler.burner`.
"""

import importlib.util
import subprocess
import sys

import pytest

from hisim.components import heat_distribution_system, heating_curve
from hisim.components.heat_distribution_system import heat_distribution_system as heat_distribution_system_module


@pytest.mark.base
@pytest.mark.parametrize(
    ("module", "name"),
    [
        (heat_distribution_system, "HeatDistributionSystemType"),
        (heat_distribution_system_module, "HeatDistributionSystemType"),
        (heating_curve, "HeatDistributionSystemType"),
    ],
)
def test_old_component_modules_no_longer_expose_moved_names(module: object, name: str) -> None:
    """The old component modules do not keep an alias of any moved shared type."""
    assert not hasattr(module, name)


@pytest.mark.base
@pytest.mark.parametrize(
    "module_name",
    [
        "hisim.components.configuration",
        "hisim.components.lpg_car_information",
        "hisim.components.shared.lpg_car_information",
        "hisim.components.lpg_local_time",
        "hisim.components.shared.lpg_local_time",
        "hisim.components.pylpg_workspace",
        "hisim.components.loadprofilegenerator_utsp_connector",
        "hisim.components.lpg_duplicate_seeding",
        "hisim.lpg.duplicate_seeding",
        "hisim.components.dual_circuit_system",
        "hisim.energy_port",
        "hisim.components.generic_boiler_burner",
        "hisim.components.air_conditioner_rating",
        "hisim.components.refrigerant_cycle",
        "hisim.components.pipe_water_node",
        "hisim.components.solar_collector_node",
        "hisim.components.advanced_battery_bslib_parameters",
        "hisim.components.generic_car_profile",
        "hisim.components.car_driving",
        "hisim.components.controller_l1_electrolyzer_h2",
    ],
)
def test_old_shared_helper_modules_are_removed(module_name: str) -> None:
    """The old modules no longer exist; what they held lives in a module of its own."""
    assert importlib.util.find_spec(module_name) is None


@pytest.mark.base
def test_shared_package_imports_no_other_component_module() -> None:
    """Importing shared code loads only the shared package and no sibling component."""
    probe = (
        "import sys; import hisim.components.shared; "
        "loaded = sorted(m for m in sys.modules if "
        "(m.startswith('hisim.components.') and m != 'hisim.components.shared') "
        "); "
        "print(' '.join(loaded))"
    )
    loaded = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True).stdout.split()

    assert loaded == []

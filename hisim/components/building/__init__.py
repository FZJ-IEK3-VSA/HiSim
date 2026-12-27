"""Building module.

This module simulates the thermal behaviour of a building using reference data from the EPISCOPE/TABULA project and
a resistor-capacitor (RC) model from the RC_BuildingSimulator project and the ISO 13790 norm.

The module contains the following classes:
    1. class BuildingState - constructs the building state.
    2. class BuildingControllerState - constructs the building controller state.
    3. class BuildingConfig - json dataclass, configurates the building class.
    4. class BuildingControllerConfig -  json dataclass, configurates the building controller class.
    5. class Building -  main class, involves building properties taken from the EPISCOPE/TABULA project database and
       calculations from the RC_BuildingSimulator project (see notes below).
       Inputs of the building class are the heating device, occupancy and weather.
       Outputs are for example temperature, stored energy and solar gains through windows.
    6. class Window - taken from the RC simulator project, calculates for example solar gains through windows.
    7. class BuildingModelParameters - computes the model parameters of the building from its building description
    8. class BuildingDescription - every quantity the model parameters need, in final form; a TABULA building gets
       it from the TABULA building derivation (TabulaBuildingDerivation(config).description)

Note on the EPISCOPE/TABULA project:
     Ths project involves a collection of multiple typologies of residences from 12 European countries, listing among others,
     heat coefficient, area, volumes, light transmissibility, house heat capacity for various residence construction elements.
     These typologies are categorized by year of construction, residence type and degree of refurbishment.
     For information, please access site: https://episcope.eu/building-typology/webtool/

Note on the RC_BuildingSimulator project:
    The functions cited in this module are at some degree based on the RC_BuildingSimulator project:
    [rc_buildingsimulator-jayathissa]:
    [1] Jayathissa, Prageeth, et al. "Optimising building net energy demand with dynamic BIPV shading." Applied Energy 202 (2017): 726-735.
    The implementation of the RC_BuildingSimulator project can be found under the following repository:
    https://github.com/architecture-building-systems/RC_BuildingSimulator

    The RC model (5R1C model) is based on the EN ISO 13790 standard and explains thermal physics with the help of an electrical circuit analogy.
    Principal components of this model are the heat fluxes Phi which are analogous to the electrical current I,
    the thermal conductances H which are the inverse of the thermal resistance and analogous to the electrical conductance G (=1/R),
    the thermal capacitance C analogous to the electrical capacitance C and
    the temperatures T which are analogous to the electrical voltage V.

Another paper using the 5R1C model from EN ISO 13790:
    [2] I. Horvat et al. "Dynamic method for calculating energy need in HVAC systems." Transactions of Famena 40 (2016): 47-62.


Note on the package layout:
    This module was split mechanically (zero behavior change) from a single 3,000-line
    ``building.py`` into a package: ``config.py`` holds ``BuildingConfig``,
    ``model_parameters.py`` holds ``BuildingModelParameters``, ``window.py`` holds ``Window``,
    ``state.py`` holds ``BuildingState`` and ``building.py`` holds ``Building``.
    ``description.py`` holds the building description, ``tabula_facts.py`` holds the typed record of
    facts only a TABULA building has, and ``tabula_derivation.py`` holds the TABULA building
    derivation, which turns a TABULA code and its overrides into a description and its TABULA facts;
    ``tabula_surfaces.py`` holds its step for the wall and roof planes that face the sky.
    ``envelope.py`` computes the solar radiation the opaque envelope absorbs and the heat the
    envelope radiates to the sky (ISO 13790 11.3) from the sky-facing surfaces, the solar windows and the door.
    ``thermal_mass.py`` derives the ISO 13790 thermal mass parameters (C_m, A_m, A_tot) from per-element areal heat
    capacities kappa_j and connects explicit per-element constructions to ``BuildingDescription``.
    ``solar_gains.py`` joined them later: the static producer of the solar
    gains through windows, walls and roof, whose cache key carries a fingerprint of its own source and of the window optics
    (``roadmap/cache_service_spec.md`` §3). It is not re-exported here -- a producer is
    imported by its module, because that module object is what the key is computed from. This
    ``__init__`` re-exports all public names, so the public import path is stable:
    ``hisim.components.building.Building`` (and the other classes) keep resolving both
    for Python imports and for the fully-qualified classname strings stored in committed
    scenario JSONs.
    ``rc_network.py`` holds ``BuildingRcNetwork``, the 5R1C network arithmetic (conductances,
    node temperatures, losses, theoretical demand) that ``Building`` inherits as a mixin; it is
    not re-exported, because ``Building`` carries its methods.

"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List

if TYPE_CHECKING:
    from hisim.components.building.building import Building
    from hisim.components.building.config import BuildingConfig
    from hisim.components.building.description import BuildingDescription, ElementDescription, OpaqueElementDescription, SkyFacingSurfaceDescription, WindowDescription
    from hisim.components.building.model_parameters import BuildingModelParameters
    from hisim.components.building.state import BuildingState
    from hisim.components.building.tabula_derivation import CellarCondition, ZeroReferenceWindowAreaError
    from hisim.components.building.tabula_facts import TabulaBuildingFacts
    from hisim.components.building.tabula_surfaces import UnclearRoofError
    from hisim.components.building.thermal_mass import (
        ExplicitBuildingElements,
        Iso13790ThermalMass,
        OpaqueElementWithHeatCapacity,
        ZoneSurfaceHeatCapacity,
        aggregate_opaque_elements,
        derive_iso_13790_thermal_mass,
    )
    from hisim.components.building.window import Window

#: Public names re-exported from one of the package's submodules, and where each lives.
_MODULE_PER_NAME: Dict[str, str] = {
    "Building": "hisim.components.building.building",
    "BuildingConfig": "hisim.components.building.config",
    "BuildingDescription": "hisim.components.building.description",
    "BuildingModelParameters": "hisim.components.building.model_parameters",
    "BuildingState": "hisim.components.building.state",
    "CellarCondition": "hisim.components.building.tabula_derivation",
    "ElementDescription": "hisim.components.building.description",
    "ExplicitBuildingElements": "hisim.components.building.thermal_mass",
    "Iso13790ThermalMass": "hisim.components.building.thermal_mass",
    "OpaqueElementDescription": "hisim.components.building.description",
    "OpaqueElementWithHeatCapacity": "hisim.components.building.thermal_mass",
    "SkyFacingSurfaceDescription": "hisim.components.building.description",
    "TabulaBuildingFacts": "hisim.components.building.tabula_facts",
    "UnclearRoofError": "hisim.components.building.tabula_surfaces",
    "Window": "hisim.components.building.window",
    "WindowDescription": "hisim.components.building.description",
    "ZeroReferenceWindowAreaError": "hisim.components.building.tabula_derivation",
    "ZoneSurfaceHeatCapacity": "hisim.components.building.thermal_mass",
    "aggregate_opaque_elements": "hisim.components.building.thermal_mass",
    "derive_iso_13790_thermal_mass": "hisim.components.building.thermal_mass",
}


def __getattr__(name: str) -> Any:
    """Resolve a lazily re-exported public name on first access (PEP 562).

    Args:
        name: the attribute asked of this package.

    Returns:
        Any: the class of that name.

    Raises:
        AttributeError: if this package has no such name.
    """
    module_name = _MODULE_PER_NAME.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module_name), name)
    globals()[name] = value
    return value


def __dir__() -> List[str]:
    """List the lazy names beside the ones already bound.

    Returns:
        List[str]: the package's attribute names.
    """
    return sorted(set(globals()) | set(_MODULE_PER_NAME))


__authors__ = "Vitor Hugo Bellotto Zago"
__copyright__ = "Copyright 2021, the House Infrastructure Project"
__credits__ = ["Dr. Noah Pflugradt"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Vitor Hugo Bellotto Zago"
__email__ = "vitor.zago@rwth-aachen.de"
__status__ = "development"

__all__ = [
    "Building",
    "BuildingConfig",
    "BuildingDescription",
    "BuildingModelParameters",
    "ElementDescription",
    "ExplicitBuildingElements",
    "Iso13790ThermalMass",
    "OpaqueElementDescription",
    "OpaqueElementWithHeatCapacity",
    "SkyFacingSurfaceDescription",
    "WindowDescription",
    "ZoneSurfaceHeatCapacity",
    "aggregate_opaque_elements",
    "derive_iso_13790_thermal_mass",
    "CellarCondition",
    "TabulaBuildingFacts",
    "UnclearRoofError",
    "ZeroReferenceWindowAreaError",
    "BuildingState",
    "Window",
]

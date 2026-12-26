"""The probes that show what the translator does with solar arrays on several roof faces, and with the surplus of an array."""

from __future__ import annotations

from typing import Any, ClassVar, Dict, List, Optional, Tuple

from hisim.renovisor.energy_management import EnergyManagement
from hisim.renovisor.vocabulary import HeatGenerator


class SolarArrayProbes:
    """The probes of a photovoltaic plan beside an installation, one for each thing a plan can do with an array.

    The mockup's roof has one face; these probes need up to four. The probes of :meth:`self_consumption_pairs` plan the use of
    the array's surplus instead.
    """

    #: The name of the probe of one kind of heat pump, and the array its house has, whose surplus the measure uses.
    SELF_CONSUMPTION_PROBE: ClassVar[str] = "pair:self_consumption_measure_on_{generator}"
    SURPLUS_ARRAY: ClassVar[Dict[str, Any]] = {"already_performed_measures.photovoltaic_system": {"faces": [{"power_in_watt": 8000}]}}

    ROOF: ClassVar[Tuple[Dict[str, Any], ...]] = (
        {"azimuth_in_degree": 180, "tilt_in_degree": 30, "area_in_m2": 60},
        {"azimuth_in_degree": 90, "tilt_in_degree": 30, "area_in_m2": 50},
        {"azimuth_in_degree": 270, "tilt_in_degree": 30, "area_in_m2": 50},
        {"azimuth_in_degree": 0, "tilt_in_degree": 30, "area_in_m2": 40},
    )
    #: One record per face.
    SOUTH: ClassVar[Dict[str, Any]] = {
        "azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 30, "power_in_watt": 3000, "installation_year": 2018,
    }
    EAST: ClassVar[Dict[str, Any]] = {"azimuth_in_degree": 90, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 2500}
    WEST: ClassVar[Dict[str, Any]] = {"azimuth_in_degree": 270, "tilt_in_degree": 30, "used_area_in_percent": 20, "power_in_watt": 2000}
    NORTH: ClassVar[Dict[str, Any]] = {"azimuth_in_degree": 0, "tilt_in_degree": 30, "used_area_in_percent": 20, "power_in_watt": 1500}
    #: The south face as a plan extends it, and as a plan replaces it.
    SOUTH_EXTENDED: ClassVar[Dict[str, Any]] = {**SOUTH, "used_area_in_percent": 60, "power_in_watt": 6000}
    SOUTH_RENEWED: ClassVar[Dict[str, Any]] = {
        "azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 30, "power_in_watt": 3600,
    }

    @classmethod
    def pairs(cls) -> Dict[str, Tuple[Dict[str, Any], Optional[List[Dict[str, Any]]]]]:
        """Return the probes by name, each the changes of the building and the package."""
        installed: Dict[str, Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]] = {
            "arrays_on_two_faces": ([], [cls.SOUTH, cls.EAST]),
            "arrays_on_four_faces": ([], [cls.SOUTH, cls.EAST, cls.WEST, cls.NORTH]),
            "array_added_beside_a_kept_one": ([cls.SOUTH], [cls.SOUTH, cls.EAST]),
            "array_extended": ([cls.SOUTH], [cls.SOUTH_EXTENDED]),
            "array_replaced": ([cls.SOUTH], [cls.SOUTH_RENEWED]),
            "array_taken_down": ([cls.SOUTH, cls.EAST], [cls.EAST]),
        }
        pairs: Dict[str, Tuple[Dict[str, Any], Optional[List[Dict[str, Any]]]]] = {}
        for name, (building, plan) in installed.items():
            inventory: Dict[str, Any] = {"building_config.envelope_details.roof.faces": [dict(face) for face in cls.ROOF]}
            if building:
                inventory["already_performed_measures.photovoltaic_system"] = {"faces": [dict(record) for record in building]}
            pairs[f"pair:{name}"] = (inventory, [{"id": "photovoltaic_system", "options": {"faces": [dict(record) for record in plan]}}])
        return {**pairs, **cls.self_consumption_pairs()}

    @classmethod
    def setup_of(cls, name: str) -> Dict[str, Any]:
        """Return what a probe's house has beside what the probe is about, which no condition of the capability document names.

        The measure that uses surplus solar power acts beside every heat pump, but buys and simulates its energy manager only
        with an array. So its probes have one; the other probes state everything themselves.

        Args:
            name: The probe's name.
        """
        names = {cls.SELF_CONSUMPTION_PROBE.format(generator=generator.value) for generator in HeatGenerator.heat_pumps()}
        return dict(cls.SURPLUS_ARRAY) if name in names else {}

    @classmethod
    def self_consumption_pairs(cls) -> Dict[str, Tuple[Dict[str, Any], Optional[List[Dict[str, Any]]]]]:
        """Return the probes of the measure that runs a heat pump on surplus solar power, one for each kind of heat pump."""
        path = "already_performed_measures.heating_system.type_of_system"
        return {
            cls.SELF_CONSUMPTION_PROBE.format(generator=generator.value): ({path: generator.value}, [{"id": EnergyManagement.MEASURE}])
            for generator in HeatGenerator.heat_pumps()
        }

"""Every sizing fact a component contributes names exactly the configuration fields it is computed from.

The realized audit prints these names under ``computed_facts``. They are written beside the computation, so this file
compares them with what the computation does.
"""

from __future__ import annotations

import copy
import dataclasses
import enum
from pathlib import Path
from typing import Any, ClassVar, Dict, Iterable, List, Set, Tuple

import pytest
from pylpg.lpgdata import ChargingStationSets, EnergyIntensityType, Households, TransportationDeviceSets, TravelRouteSets

from hisim.components.building import BuildingConfig
from hisim.components.building.tabula_derivation import TabulaBuildingDerivation
from hisim.components.heat_distribution_system import HeatDistributionControllerConfig
from hisim.components.lpg_household import LpgDataAcquisitionMode, LpgHouseholdConfig
from hisim.config import FactContribution, SizingContext, SizingLaw, presets_of
from hisim.config.sizing import SizedFieldMetadata, is_auto
from hisim.loadtypes import HeatDistributionSystemType, InstallationLocation
from hisim.simulationparameters import SimulationParameters
from tests.test_config_contracts import ComponentConfigScan


class DeclaredInputs:
    """Compares the inputs a contribution declares with those its computation uses, on differing configurations.

    A fact computed from exactly the declared inputs keeps its value when they are written into another configuration of
    the class, and changes when one of them is left out. A contribution that reads a prepared result depends on its
    configuration through the request for that result, so the requests are compared instead.
    """

    #: Stands for every number the sizing would fill: a temperature, a power or a volume every contribution accepts.
    SIZED_NUMBER: ClassVar[float] = 20.0

    @classmethod
    def configurations_of(cls, config_class: type, folder: Path) -> List[List[Any]]:
        """The configurations of a class, in groups within which any two may exchange their fields.

        They are the presets and the cases below that no preset covers, each once as it is and once with other numbers
        and switches.
        """
        name = ComponentConfigScan.PROBE_NAME
        groups: List[List[Any]] = [[builder.build(name) for builder in presets_of(config_class).values()]]
        first = groups[0][0]
        if config_class is BuildingConfig:
            flats = BuildingConfig.for_tabula_code(name, building_code="DE.N.MFH.05.Gen.ReEx.001.001")
            overrides = {field: 0.5 if "u_value" in field else 100.0 for field in BuildingConfig.TABULA_OVERRIDE_FIELDS}
            overridden = dataclasses.replace(first, **{**overrides, "total_base_area_in_m2": None})
            pinned = dataclasses.replace(first, max_thermal_building_demand_in_watt=9000.0)
            groups[0] += [flats, overridden, pinned, dataclasses.replace(flats, total_base_area_in_m2=90.0)]
            description = dataclasses.replace(
                TabulaBuildingDerivation(overridden).description,
                use_air_change_rate_per_hour=0.6,
                infiltration_air_change_rate_per_hour=0.3,
                thermal_bridging_surcharge_in_watt_per_m2_per_kelvin=0.2,
            )
            groups.append([
                BuildingConfig.for_description(name, each, InstallationLocation.HEATED_ZONE)
                for each in (TabulaBuildingDerivation(first).description, description)
            ])
        elif config_class is HeatDistributionControllerConfig:
            groups[0].append(dataclasses.replace(first, heating_system=HeatDistributionSystemType.RADIATOR))
        elif config_class is LpgHouseholdConfig:
            (folder / "another profile").mkdir()
            (folder / "another profile" / "file").touch()
            predefined = dataclasses.replace(first, data_acquisition_mode=LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE)
            computed = dataclasses.replace(first, data_acquisition_mode=LpgDataAcquisitionMode.USE_COMPUTED_PROFILE)
            groups[0] += [
                predefined,
                dataclasses.replace(predefined, name_of_predefined_loadprofile="another profile", predefined_loadprofile_filepaths=str(folder)),
                computed,
                dataclasses.replace(
                    computed,
                    household=Households.CHR02_Couple_30_64_age_with_work,
                    energy_intensity=EnergyIntensityType.EnergyIntensive,
                    travel_route_set=TravelRouteSets.Travel_Route_Set_for_15km_Commuting_Distance,
                    transportation_device_set=TransportationDeviceSets.Bus_and_Bicycles_no_Car,
                    charging_station_set=ChargingStationSets.Charging_At_Home_with_00_5_kW,
                ),
            ]
        return [[version for config in group for version in cls.versions_of(config)] for group in groups]

    @classmethod
    def versions_of(cls, config: Any) -> Tuple[Any, Any]:
        """The configuration with its sized fields filled, and one with every number and every switch changed."""
        plain, changed = copy.copy(config), copy.copy(config)
        for field in dataclasses.fields(config):
            value = getattr(config, field.name)
            other = value
            if is_auto(value) or isinstance(value, SizingLaw):
                value_type = field.metadata.get(SizedFieldMetadata.VALUE_TYPE)
                value, other = list(value_type)[:2] if isinstance(value_type, enum.EnumMeta) else (cls.SIZED_NUMBER, 1.01 * cls.SIZED_NUMBER)
            elif isinstance(value, bool):
                other = not value
            elif isinstance(value, (int, float)):
                other = 1.01 * value + 0.001
            setattr(plain, field.name, value)
            setattr(changed, field.name, other)
        return plain, changed

    @staticmethod
    def computed(contribution: FactContribution, config: Any) -> Dict[str, Any]:
        """What the configuration decides of every fact: its value, or the requests for the results it is read from."""
        if not contribution.prepared:
            return dict(contribution.compute(config, SizingContext()))
        parameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=60)
        requests = [step.requests_of(config, parameters, {}) for step in config.PREPARATION_STEPS if step.kind in contribution.prepared]
        return dict.fromkeys(contribution.facts, requests)

    @classmethod
    def fields_read(cls, contribution: FactContribution, config: Any) -> Set[str]:
        """The attributes of the configuration the contribution reads, noted by a copy of it that is asked instead."""
        read: Set[str] = set()

        class Recorder(type(config)):  # type: ignore[misc]
            """The configuration's class, noting every attribute it is asked for."""

            def __getattribute__(self, name: str) -> Any:
                read.add(name)
                return super().__getattribute__(name)

        recorder = copy.copy(config)
        recorder.__class__ = Recorder
        cls.computed(contribution, recorder)
        return read

    @classmethod
    def with_values(cls, target: Any, source: Any, names: Iterable[str]) -> Any:
        """A copy of ``target`` with the named values of ``source``; a dotted name changes that part of a field alone."""
        changed = copy.copy(target)
        for name in names:
            field, _dot, part = name.partition(".")
            value = getattr(source, field)
            # not setattr: a building description is frozen
            object.__setattr__(changed, field, cls.with_values(getattr(changed, field), value, [part]) if part else value)
        return changed

    @classmethod
    def is_used(cls, contribution: FactContribution, fact: str, config: Any, others: List[Any], name: str) -> bool:
        """Whether leaving ``name`` out of the fact's inputs changes the fact, or makes it impossible, for one of ``others``."""
        names = [each for each in cls.fields_of(contribution, config)[fact] if each != name]
        expected = cls.computed(contribution, config)[fact]
        for other in others:
            try:
                if cls.computed(contribution, cls.with_values(other, config, names))[fact] != expected:
                    return True
            except (KeyError, ValueError):
                return True
        return False

    @staticmethod
    def fields_of(contribution: FactContribution, config: Any) -> Dict[str, List[str]]:
        """The configuration fields each fact declares as its inputs, without the facts the contribution reads."""
        resolved = contribution.resolve_provenance("", config, SizingContext(), dict.fromkeys(contribution.reads, "read"))
        assert resolved is not None, f"{type(config).__name__} contributes {contribution.facts} without provenance"
        return {fact: [source[1:] for source, _value in inputs if source.startswith(".")] for fact, inputs in resolved.items()}


@pytest.mark.base
def test_every_contributed_fact_names_exactly_the_fields_it_is_computed_from(tmp_path: Path) -> None:
    """The audit's ``computed_facts`` is true for every component: no declared input is unused and none is missing.

    Failure mode caught: a computation that starts to read another field, or a declaration that names a field the
    computation does not use in this mode.
    """
    checked = set()
    classes, _failures = ComponentConfigScan.collect()
    for config_class in classes:
        for contribution in getattr(config_class, FactContribution.CLASS_ATTRIBUTE):
            used: Dict[Tuple[str, str], bool] = {}
            for group in DeclaredInputs.configurations_of(config_class, tmp_path):
                for config in group:
                    read = DeclaredInputs.fields_read(contribution, config)
                    expected = DeclaredInputs.computed(contribution, config)
                    for fact, names in DeclaredInputs.fields_of(contribution, config).items():
                        where = f"{config_class.__name__}, {fact} of {config}"
                        assert {name.partition(".")[0] for name in names} <= read, f"{where}: declares fields it does not read"
                        for other in group:
                            alike = DeclaredInputs.with_values(other, config, names)
                            assert DeclaredInputs.computed(contribution, alike)[fact] == expected[fact], f"{where}: an input is missing"
                        for name in names:
                            key = (fact, name)
                            used[key] = used.get(key, False) or DeclaredInputs.is_used(contribution, fact, config, group, name)
            assert all(used.values()), f"{config_class.__name__} declares unused inputs: {[key for key, is_used in used.items() if not is_used]}"
            checked.add(config_class.__name__)
    assert len(checked) >= 11

"""A house and a plan v1 could state translate to the same energy system under schema version 2.

The switch to the calculation request's schema version 2 (bead hisim-route-e-request-wrapper-16cb)
changes where a value is stated, not what HiSim does with it: the behaviour rule of the switch is
that a house and plan v1 could state produce the same energy-system file and the same results
under v2, except where an owner decision or the spec says otherwise.

The worked mockup is stated in both forms. Its v1 form is the vendored mockup of renovisorissues
``15bf576`` as HiSim vendored it until the switch (``v1_mockup/calculation-request.mockup-1.yaml``,
``git show ae07d9832:hisim/renovisor/contract/calculation-request.mockup-1.yaml``), and the v1
translator's two files for it -- the package and the baseline -- were written by the last v1
translator, main's ``10aa67133`` (translator 3.0.0 with the emitter rating of #1339 and #1315), and are
kept beside it, since the v1 translator no longer exists (structural base-twin updates such as new components or
variant options are mirrored into ``package.energy_system.yaml`` so the comparison stays focused on translator
differences). The v2 form is the vendored mockup of
renovisorissues ``d44f78b``. Both are compared by the sized configuration of every component, and
:attr:`TestTheMockupUnderBothSchemaVersions.DIFFERENCES` lists what may differ: the package's low-temperature
radiators are written as themselves, where the v1 translator wrote floor heating; its heat pump is rated at its
emitters' design flow temperature, where the v1 translator had a floor of 52 °C; and the array states a power of
12 030 W, where the v1 file states the share of the roof that came to it. The baseline differs in nothing but
the array: a house without photovoltaics has none, where the v1 file has one of 0 W.
"""

import dataclasses
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar, Dict, Iterable, Mapping, Tuple

import pytest
import yaml

from hisim.energy_system.assemblies.twins import COMPOSED_TWINS
from hisim.energy_system.loader import load_energy_system
from hisim.renovisor.apply import apply
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import RealizedTwin
from hisim.renovisor.request import Request
from hisim.renovisor.translate import TranslatedSystem, translate
from hisim.renovisor.whitelist import Whitelist


@pytest.mark.base
class TestTheMockupUnderBothSchemaVersions:
    """The v2 mockup's package and baseline translate to the v1 translator's files, but for the name."""

    #: The directory holding the v1 mockup and the v1 translator's two files for it.
    V1_DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parent / "v1_mockup"

    #: The package's emitters, their rating at 20 °C, which depends on their kind since the house is set to 21 °C, and
    #: their design point: v1's value and today's.
    EMITTER: ClassVar[Tuple[str, str]] = ("FLOORHEATING", "LOW_TEMPERATURE_RADIATOR")
    RATING: ClassVar[Tuple[Any, Any]] = (pytest.approx(14010.8, abs=0.1), pytest.approx(13419.9, abs=0.1))
    DESIGN_POINT: ClassVar[Mapping[str, Tuple[float, float]]] = {
        "emitter_design_supply_temperature_in_celsius": (35.0, 45.0),
        "emitter_design_return_temperature_in_celsius": (28.0, 35.0),
    }

    #: The package's one array, by the roof face the mockup names.
    ARRAY: ClassVar[str] = "pv-azimuth_180_tilt_30-PVSystem"

    #: Per file, the fields whose value differs, by component: the v1 translator's value and today's. The array's 12030 W
    #: are what v1's share of the roof came to on this house.
    DIFFERENCES: ClassVar[Mapping[str, Mapping[str, Mapping[str, Tuple[Any, Any]]]]] = MappingProxyType(
        {
            "package.energy_system.yaml": {
                "HeatDistributionController": {"heating_system": EMITTER, "emitter_design_load_in_watt": RATING},
                "HeatDistributionSystem": {
                    "heating_system": EMITTER,
                    "emitter_design_load_in_watt": RATING,
                    "water_mass_flow_rate_in_kg_per_second": (0.43, 0.3),
                    **DESIGN_POINT,
                },
                "HeatingCurveController": {"heat_distribution_system_type": EMITTER, "emitter_design_load_in_watt": RATING, **DESIGN_POINT},
                "MoreAdvancedHeatPumpHPLibControllerSH": {
                    "heat_distribution_system_type": EMITTER,
                    "storage_heat_capacity_in_joule_per_kelvin": (pytest.approx(2603251.8, abs=1.0), pytest.approx(2617930.7, abs=1.0)),
                },
                "MoreAdvancedHeatPumpHPLib": {
                    "flow_temperature_in_celsius": (52.0, 45.0),
                    "set_thermal_output_power_in_watt": (pytest.approx(12556.1, abs=0.1), pytest.approx(12626.9, abs=0.1)),
                    "minimum_thermal_output_power_in_watt": (pytest.approx(3139.0, abs=0.1), pytest.approx(3156.7, abs=0.1)),
                    "massflow_nominal_secondary_side_in_kg_per_s": (pytest.approx(0.6008, abs=1e-4), pytest.approx(0.6042, abs=1e-4)),
                },
                "SimpleHotWaterStorage": {
                    "volume_heating_water_storage_in_liter": (627.81, 631.35),
                    "heat_transfer_coefficient_in_watt_per_m2_per_kelvin": (pytest.approx(0.6584, abs=1e-4), pytest.approx(0.6572, abs=1e-4)),
                },
                "PVSystem": {"power_in_watt": (12029.54, 12030.0), "share_of_maximum_pv_potential": (0.6, 1.0)},
            },
            "baseline.energy_system.yaml": {},
        }
    )

    @classmethod
    def translated(cls, with_package: bool) -> TranslatedSystem:
        """Return the v2 mockup's translation, with its package or as its baseline."""
        document = ContractFiles.request_mockup()
        if not with_package:
            document["package"]["measures"] = []
        request = Request.parse(document)
        whitelist = Whitelist.load()
        return translate(request, apply(request, request.measures, whitelist), whitelist)

    @staticmethod
    def fields_of(configs: Iterable[Tuple[str, Any]]) -> Dict[str, Dict[str, Any]]:
        """Return every component's configuration by component and field, enum members as their names, without the component's address."""
        table: Dict[str, Dict[str, Any]] = {}
        for name, config in configs:
            fields = dataclasses.asdict(config)
            del fields["component_id"]
            table[name] = {key: value.name if isinstance(value, Enum) else value for key, value in fields.items()}
        return table

    @pytest.mark.parametrize(
        ("with_package", "file_name", "names"),
        [
            (True, "package.energy_system.yaml", "household_heatpump_building_sizer"),
            (False, "baseline.energy_system.yaml", "household_gas_building_sizer"),
        ],
    )
    def test_every_component_is_configured_as_the_v1_translator_did(self, with_package: bool, file_name: str, names: str) -> None:
        """Every component's sized configuration is that of the v1 file, but for the listed fields.

        The components are compared under the names of the v1 file. A house without photovoltaics has no array today,
        where the v1 file has one of 0 W.
        """
        system = self.translated(with_package)
        rename = {**COMPOSED_TWINS[names].rename, self.ARRAY: "PVSystem"}
        today = self.fields_of((rename.get(name, name), config) for name, _, config in RealizedTwin.of(system.model).components)
        v1 = self.fields_of((name, config) for name, _, config in RealizedTwin.of(load_energy_system(self.V1_DIRECTORY / file_name)).components)
        if not with_package:
            assert v1.pop("PVSystem")["power_in_watt"] == 0
        assert set(today) == set(v1)
        differing = {
            name: {key: (v1[name][key], value) for key, value in fields.items() if v1[name][key] != value} for name, fields in today.items()
        }
        assert {name: fields for name, fields in differing.items() if fields} == self.DIFFERENCES[file_name]

    def test_the_v1_mockup_is_refused_by_its_schema_version_alone(self) -> None:
        """The v1 body is a v1 body: one problem, ``schema_version.unsupported``, accepting 2."""
        from hisim.renovisor.request import ProblemCode, RequestError  # pylint: disable=import-outside-toplevel

        v1 = yaml.safe_load((self.V1_DIRECTORY / "calculation-request.mockup-1.yaml").read_text(encoding="utf-8"))
        with pytest.raises(RequestError) as refused:
            Request.parse(v1)
        assert [(problem.path, problem.code, problem.accepted) for problem in refused.value.problems] == [
            ("schema_version", ProblemCode.SCHEMA_VERSION_UNSUPPORTED, (2,))
        ]

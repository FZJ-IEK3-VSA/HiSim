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
renovisorissues ``d44f78b``. Three differences are allowed in both files and none else: the
document's ``name``, the hash of the request body, which differs because the body does; the
translator version its ``description`` names (3.0.0 then, :data:`TRANSLATOR_VERSION` now); and the
emitters' design-supply class, which every translation writes since bead
hisim-emitter-design-point-by-generator-f3c5 and the v1 translator did not (the baseline's radiators
``CONVENTIONAL`` for its gas boiler, the package's new emitters ``LOW_TEMPERATURE`` for its heat
pump since bead hisim-renovisor-kept-emitter-design-point-f080). Since contract ``a2dc2f4`` the
package's PV is a fourth: the roof share is gone from the contract, and the v2 mockup states the
array as one face record of 12 030 W, the power v1's 60 % share came to on this house (12 029.54 W,
which HiSim's roof-area law gave at sizing), where the v1 file states the share. Since bead
hisim-renovisor-drop-52c-rating-floor-3c7r the package's heat-pump rating flow temperature is a
fifth: the v1 translator enforced a 52 °C floor even on floor heating, whereas the current
translator rates the heat pump at the emitters' design flow temperature. The package's emitters are a
sixth: its low-temperature radiators are written as themselves since Ireland has a cost row for them
(translator 6.4.0), where the v1 translator wrote floor heating.
"""

from pathlib import Path
from typing import Any, ClassVar, Dict, Tuple

import pytest
import yaml

from hisim.renovisor import TRANSLATOR_VERSION
from hisim.renovisor.apply import apply
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.request import Request
from hisim.renovisor.translate import translate
from hisim.renovisor.whitelist import Whitelist


@pytest.mark.base
class TestTheMockupUnderBothSchemaVersions:
    """The v2 mockup's package and baseline translate to the v1 translator's files, but for the name."""

    #: The directory holding the v1 mockup and the v1 translator's two files for it.
    V1_DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parent / "v1_mockup"

    #: The recorded twins both translations ran against.
    BASE_FILES: ClassVar[Path] = Path(__file__).resolve().parents[2] / "energy_systems"

    #: The key of a translated file that differs with the request body: its content hash.
    NAME_KEY: ClassVar[str] = "name"

    #: The key naming the translator version, and the version the v1 files were written by.
    DESCRIPTION_KEY: ClassVar[str] = "description"
    V1_TRANSLATOR_VERSION: ClassVar[str] = "3.0.0"

    #: The heat-distribution controller's field the v1 translator predates: the emitters' design-supply class, which
    #: every translation writes since bead hisim-emitter-design-point-by-generator-f3c5 (#1369), per emitter origin
    #: since bead hisim-renovisor-kept-emitter-design-point-f080 (owner decision 2026-12-12).
    DESIGN_SUPPLY_CLASS_PATH: ClassVar[Tuple[str, str, str]] = (
        "components",
        "HeatDistributionController",
        "config",
    )
    DESIGN_SUPPLY_CLASS_FIELD: ClassVar[str] = "emitter_design_supply_class"

    @classmethod
    def translated(cls, with_package: bool) -> Dict[str, Any]:
        """Return the v2 mockup's translation, with its package or as its baseline, as parsed YAML."""
        document = ContractFiles.request_mockup()
        if not with_package:
            document["package"]["measures"] = []
        request = Request.parse(document)
        whitelist = Whitelist.load()
        applied = apply(request, request.measures, whitelist)
        return dict(yaml.safe_load(translate(request, applied, cls.BASE_FILES, whitelist).yaml_text))

    #: The PV system's config in a translated file, and the v1 share and the v2 power that stand for one array.
    PV_CONFIG_PATH: ClassVar[Tuple[str, str, str]] = ("components", "PVSystem", "config")
    V1_SHARE: ClassVar[Tuple[str, float]] = ("share_of_maximum_pv_potential", 0.6)
    V2_POWER: ClassVar[Tuple[str, float]] = ("power_in_watt", 12030.0)

    #: The heat pump's rating flow temperature: v1 enforced a 52 °C floor; bead
    #: hisim-renovisor-drop-52c-rating-floor-3c7r dropped that floor so floor heating rates at 35 °C.
    HP_CONFIG_PATH: ClassVar[Tuple[str, str, str]] = ("components", "MoreAdvancedHeatPumpHPLib", "config")
    HP_RATING_FLOW_FIELD: ClassVar[str] = "flow_temperature_in_celsius"
    V1_HP_RATING_FLOW_C: ClassVar[float] = 52.0
    V2_HP_RATING_FLOW_C: ClassVar[float] = 45.0

    @classmethod
    def recorded(cls, file_name: str) -> Dict[str, Any]:
        """Return one of the v1 translator's files for the v1 mockup, as parsed YAML."""
        return dict(yaml.safe_load((cls.V1_DIRECTORY / file_name).read_text(encoding="utf-8")))

    @pytest.mark.parametrize(("with_package", "file_name"), [(True, "package.energy_system.yaml"), (False, "baseline.energy_system.yaml")])
    def test_the_energy_system_is_the_v1_translators_but_for_its_name(self, with_package: bool, file_name: str) -> None:
        """Every key of the file is the v1 translator's, but the name, the version, one newer field, the PV and the emitters.

        The newer field is the emitters' design-supply class, which the v1 translator did not write; the package's PV
        states its power where the v1 file states a roof share, and its emitters are the radiators the request names
        where the v1 file has floor heating.
        """
        v2 = self.translated(with_package)
        v1 = self.recorded(file_name)
        assert v2.pop(self.NAME_KEY) != v1.pop(self.NAME_KEY)
        assert v2.pop(self.DESCRIPTION_KEY) == v1.pop(self.DESCRIPTION_KEY).replace(self.V1_TRANSLATOR_VERSION, TRANSLATOR_VERSION)
        controller_config = v2
        for key in self.DESIGN_SUPPLY_CLASS_PATH:
            controller_config = controller_config[key]
        # The package's new radiators are designed for its heat pump, the baseline's radiators for its gas boiler.
        assert controller_config.pop(self.DESIGN_SUPPLY_CLASS_FIELD) == ("LOW_TEMPERATURE" if with_package else "CONVENTIONAL")
        if with_package:
            v1_emitters = v1
            for key in self.DESIGN_SUPPLY_CLASS_PATH:
                v1_emitters = v1_emitters[key]
            assert (v1_emitters.pop("heating_system"), controller_config.pop("heating_system")) == ("FLOORHEATING", "LOW_TEMPERATURE_RADIATOR")
            v1_pv, v2_pv = (document[self.PV_CONFIG_PATH[0]][self.PV_CONFIG_PATH[1]][self.PV_CONFIG_PATH[2]] for document in (v1, v2))
            assert (v1_pv.pop(self.V1_SHARE[0]), v2_pv.pop(self.V2_POWER[0])) == (self.V1_SHARE[1], self.V2_POWER[1])
            v1_hp, v2_hp = (document[self.HP_CONFIG_PATH[0]][self.HP_CONFIG_PATH[1]][self.HP_CONFIG_PATH[2]] for document in (v1, v2))
            assert (v1_hp.pop(self.HP_RATING_FLOW_FIELD), v2_hp.pop(self.HP_RATING_FLOW_FIELD)) == (
                self.V1_HP_RATING_FLOW_C,
                self.V2_HP_RATING_FLOW_C,
            )
        assert v2 == v1

    def test_the_v1_mockup_is_refused_by_its_schema_version_alone(self) -> None:
        """The v1 body is a v1 body: one problem, ``schema_version.unsupported``, accepting 2."""
        from hisim.renovisor.request import ProblemCode, RequestError  # pylint: disable=import-outside-toplevel

        v1 = yaml.safe_load((self.V1_DIRECTORY / "calculation-request.mockup-1.yaml").read_text(encoding="utf-8"))
        with pytest.raises(RequestError) as refused:
            Request.parse(v1)
        assert [(problem.path, problem.code, problem.accepted) for problem in refused.value.problems] == [
            ("schema_version", ProblemCode.SCHEMA_VERSION_UNSUPPORTED, (2,))
        ]

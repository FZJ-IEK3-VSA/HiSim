"""An air conditioner of unstated size in translated houses: for which house it is sized, and that the costs use the same size."""

import copy
import json
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple

import pytest

from hisim.loadtypes import AirConditionerType
from hisim.renovisor.capabilities import CapabilityDocument, ProbeSet
from hisim.renovisor.cooling import AirConditioning
from hisim.renovisor.cooling_unit import CoolingUnit
from hisim.renovisor.report import ReportStatus
from hisim.renovisor.roles import WriteOrigin
from hisim.renovisor.run import Calculation, ExitCode
from hisim.renovisor.simulation import Period
from hisim.renovisor.translate import TranslatedSystem
from tests.renovisor.test_air_conditioning import Units
from tests.renovisor.test_translate import baseline, translate


class Dutch:
    """A Dutch terraced house as built, whose envelope is left to the typology."""

    INSULATION: ClassVar[Tuple[str, ...]] = ("external_insulation", "solid_ground_floor_insulation", "top_floor_ceiling_insulation")

    @staticmethod
    def house(options: Optional[Mapping[str, Any]], floor_area_in_m2: float = 110.0, cooling_set_point_in_celsius: float = 25.0) -> Dict[str, Any]:
        """Return the request without a package, its house with the unit or without one for None."""
        return baseline({
            "location": {"country_code": "NL"},
            "building_config.general": {
                "tabula_building_type": "TH", "construction_year": 1970, "conditioned_floor_area_in_m2": floor_area_in_m2,
            },
            "building_config.envelope_details": {},
            "already_performed_measures.windows": {}, "already_performed_measures.external_doors": {},
            "occupancy_config.residents_count": 2, Units.OCCURRENCE: "none" if options is None else dict(options),
            Units.SET_POINTS: {"cooling_setpoint_in_celsius": cooling_set_point_in_celsius},
        })

    @classmethod
    def insulated(cls, document: Mapping[str, Any]) -> Dict[str, Any]:
        """Return the request with a package that insulates the facade, the floor and the roof."""
        with_plan = copy.deepcopy(dict(document))
        with_plan["package"]["measures"].extend(
            {"id": measure_id, "options": {"thickness_in_mm": 160, "material": ProbeSet.material_for(measure_id)}} for measure_id in cls.INSULATION
        )
        return with_plan


class Sizes:
    """The size of a translated unit in the energy system, in kW, and in the costs."""

    @staticmethod
    def simulated(system: TranslatedSystem) -> float:
        """Return the size written into the cooling assembly.

        The expanded component does not name it for a unit of 3.5 kW, because that is the preset's own size.
        """
        (point,) = system.model.imports["cooling"].parameters["cooling_points"]
        return float(point["capacity_in_watt"]) / 1000.0

    @staticmethod
    def priced(system: TranslatedSystem, subject: str) -> List[float]:
        """Return the size of each purchase of a cost subject."""
        return [facts.size for name, facts in Units.purchases(system).items() if name == subject]

    @staticmethod
    def registered(system: TranslatedSystem) -> List[float]:
        """Return the size of each air conditioner in the register of what the house has."""
        assert system.economic_context is not None
        return [asset.size for asset in system.economic_context.existing_assets.assets if "air_conditioners" in str(asset.subject)]


@pytest.mark.base
class TestTheSizeOfAUnit:
    """The Dutch house of 110 m2 needs 3887 W as built; one of 95 m2 needs 3380 W as built and 2404 W insulated."""

    SMALL_IN_M2: ClassVar[float] = 95.0

    def test_a_planned_unit_is_sized_for_the_house(self) -> None:
        """3887 W takes a unit of 5 kW, simulated and priced, and the report names the load, the size and the reason."""
        system = translate(Units.planned({"type_of_system": "split"}, Dutch.house(None)))

        assert (Sizes.simulated(system), Sizes.priced(system, "air_conditioners")) == (5.0, [5.0])
        status, note = Units.option_line(system, "cooling_rating_points")
        assert status is ReportStatus.DEFAULTED and note is not None
        assert note.startswith("no cooling point stated, so the unit is sized for the house after the package: ")
        assert "It needs 3887 W and gets 5000 W, with an efficiency of 3.572 at 35 °C" in note

    def test_a_planned_unit_is_sized_for_the_house_after_the_package(self) -> None:
        """The insulation is there when the unit is installed, so a smaller unit is enough."""
        system = translate(Units.planned({}, Dutch.insulated(Dutch.house(None, self.SMALL_IN_M2))))
        assert (Sizes.simulated(system), Sizes.priced(system, "air_conditioners")) == (2.5, [2.5])

    def test_the_house_s_own_unit_is_sized_for_the_house_before_the_package(self) -> None:
        """It was bought for the house without insulation, and the package does not change it."""
        document = Dutch.insulated(Dutch.house({"type_of_system": "split"}, self.SMALL_IN_M2))
        system = translate(document)

        system.report.assert_complete(document)
        assert (Sizes.simulated(system), Sizes.priced(system, "existing_air_conditioners"), Sizes.registered(system)) == (3.5, [3.5], [3.5])
        line = system.report.line(f"home_inventory.{Units.OCCURRENCE}.cooling_rating_points")
        assert line is not None and (line.status, line.value) == (ReportStatus.DEFAULTED, [Units.point(35.0, 3.694, 3500.0)])
        assert "sized for the house before the package" in str(line.note) and "It needs 3380 W and gets 3500 W" in str(line.note)

    def test_a_house_without_a_package_is_named_so(self) -> None:
        """A request without measures has no house before the package, so the note says just "the house"."""
        line = translate(Dutch.house({})).report.line(f"home_inventory.{Units.OCCURRENCE}.cooling_rating_points")
        assert line is not None and "so the unit is sized for the house: the smallest usual size" in str(line.note)

    def test_a_replaced_unit_keeps_its_own_size_in_the_costs(self) -> None:
        """The old unit was sized for the house before the package, the new one for the house after it."""
        system = translate(Units.planned({}, Dutch.insulated(Dutch.house({}, self.SMALL_IN_M2))))
        assert (Sizes.simulated(system), Sizes.priced(system, "air_conditioners"), Sizes.registered(system)) == (2.5, [2.5], [3.5])

    def test_the_cooling_set_point_counts(self) -> None:
        """At 23 °C the smaller house needs 4096 W instead of 3380 W, which takes a unit of 5 kW."""
        assert Sizes.simulated(translate(Dutch.house({}, self.SMALL_IN_M2, cooling_set_point_in_celsius=23.0))) == 5.0

    @pytest.mark.parametrize("is_planned, expected_in_kilowatt", [(True, 5.0), (False, 3.5)])
    def test_a_planned_cooling_set_point_counts_for_a_planned_unit_only(self, is_planned: bool, expected_in_kilowatt: float) -> None:
        """A package that lowers the set point from 25 to 23 °C asks for a larger new unit; the house's own was bought for 25 °C."""
        document = Units.planned({}, Dutch.house(None, self.SMALL_IN_M2)) if is_planned else Dutch.house({}, self.SMALL_IN_M2)
        document["package"]["measures"].append({"id": "temperature_setpoints", "options": {"cooling_setpoint_in_celsius": 23.0}})
        system = translate(document)
        subject = "air_conditioners" if is_planned else "existing_air_conditioners"
        assert (Sizes.simulated(system), Sizes.priced(system, subject)) == (expected_in_kilowatt, [expected_in_kilowatt])

    @pytest.mark.parametrize(
        "options, origin",
        [({}, WriteOrigin.REQUEST_DEFAULT), ({"cooling_rating_points": [Units.point(35, 3.0, 1200)]}, WriteOrigin.REQUEST_CONVERTED)],
        ids=["sized for the house", "stated"],
    )
    def test_the_report_says_whether_the_size_was_stated(self, options: Mapping[str, Any], origin: WriteOrigin) -> None:
        """The points of a unit without a cooling point are a default, stated ones come from the request, and no request states a smallest power."""
        report = translate(Units.planned(options, Dutch.house(None))).report
        entry = report.write_entry("imports.cooling.parameters.cooling_points")
        assert entry is not None and entry.origin is origin
        smallest_power = report.write_entry("imports.cooling.parameters.minimum_power_share")
        assert smallest_power is not None and smallest_power.origin is WriteOrigin.TRANSLATOR_CHOICE
        assert smallest_power.value == pytest.approx(0.36 if options else 0.25)  # 1.2 kW, smaller than any data sheet, and 5 kW

    def test_a_load_above_the_largest_size_is_rounded_up_to_half_a_kilowatt(self) -> None:
        """A house of 300 m2 needs more than 7.1 kW, and the note says how the size was chosen."""
        system = translate(Units.planned({}, Dutch.house(None, floor_area_in_m2=300.0)))

        assert (Sizes.simulated(system), Sizes.priced(system, "air_conditioners")) == (10.5, [10.5])
        note = Units.option_line(system, "cooling_rating_points")[1]
        assert "10500 W (the load rounded up to a multiple of 500 W, because the largest usual unit has 7100 W)" in str(note)
        assert "an efficiency of 3.303 at 35 °C, typical of 32 split units of 8 makers (their size nearest to it, 7100 W)" in str(note)

    @pytest.mark.parametrize("is_planned", [True, False])
    def test_a_stated_capacity_applies_unchanged(self, is_planned: bool) -> None:
        """A unit of 1.2 kW is far too small for the house and stays as it is."""
        options = {"cooling_rating_points": [Units.point(35, 3.0, 1200)]}
        system = translate(Units.planned(options, Dutch.house(None)) if is_planned else Dutch.house(options))
        assert (Sizes.simulated(system), Sizes.priced(system, "air_conditioners" if is_planned else "existing_air_conditioners")) == (1.2, [1.2])

    def test_the_note_of_a_unit_within_the_sizes(self) -> None:
        """Only a unit above the largest size gets the sentence on the rounding."""
        assert "rounded up" not in AirConditioning.sized_note(CoolingUnit.for_load(7100.0, AirConditionerType.SPLIT), AirConditioning.HOUSE_AFTER_THE_PACKAGE)
        assert "rounded up" in AirConditioning.sized_note(CoolingUnit.for_load(7101.0, AirConditionerType.SPLIT), AirConditioning.HOUSE_AFTER_THE_PACKAGE)

    def test_the_note_of_a_house_that_needs_more_than_hisim_simulates(self) -> None:
        """A load of 55 kW gets the 50 kW the assembly takes, and the note says that this is less than the load."""
        assert "50000 W (less than the load, because it is the largest unit HiSim simulates)" in AirConditioning.sized_note(
            CoolingUnit.for_load(55000.0, AirConditionerType.SPLIT), AirConditioning.HOUSE_BEFORE_THE_PACKAGE
        )


@pytest.mark.base
def test_the_weather_of_the_sizing_is_kept_in_the_named_cache_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The cache directory a calculation is given outranks the environment while the house is translated too."""
    named, of_the_environment = tmp_path / "named", tmp_path / "environment"
    monkeypatch.setenv("HISIM_CACHE_DIRECTORIES", str(of_the_environment))
    request = tmp_path / "request.json"
    request.write_text(json.dumps(Units.planned({}, Dutch.house(None))), encoding="utf-8")

    assert Calculation(request_path=request, output_directory=tmp_path / "out", cache_directory=named).translate_only() is ExitCode.FINISHED
    assert list(named.glob("weather_series_*")) and list(named.glob("building_solar_gains_*"))
    assert not of_the_environment.exists()


@pytest.mark.renovisor_probes
def test_the_capability_document_says_how_the_size_is_chosen(capability_document: CapabilityDocument) -> None:
    """Unstated cooling points give a unit sized for the house, and the heating points are on the list of what is not simulated."""
    options = {
        option["name"]: option for entry in capability_document.body["measures"] if entry["measure_id"] == "air_conditioners"
        for option in entry["options"]
    }
    for name, status, note in (
        (
            "cooling_rating_points", ReportStatus.DEFAULTED,
            "no cooling point stated, so the unit is sized for the house after the package: the smallest usual size that covers the cooling it "
            "needs at its set point on all but the three days of the weather year with the highest load. It needs 0 W and gets 2000 W, with "
            "an efficiency of 4.099 at 35 °C, typical of 32 split units of 8 makers (their size nearest to it, 2500 W); heating points do not say how much a unit cools",
        ),
        (
            "heating_rating_points", ReportStatus.NOT_IMPLEMENTED_YET,
            "HiSim simulates no heating with an air conditioner; the price is per kW of cooling.",
        ),
    ):
        assert options[name] == {"name": name, "status": status.value, "access_level": "advanced", "required": False, "note": note}, name


@pytest.mark.system_setups
def test_a_whole_calculation_simulates_and_prices_one_size(tmp_path: Path) -> None:
    """The run of one day in January has the unit the whole weather year asks for, and the costs buy that unit."""
    request = tmp_path / "request.json"
    request.write_text(json.dumps(Units.planned({}, Dutch.insulated(Dutch.house({}, TestTheSizeOfAUnit.SMALL_IN_M2)))), encoding="utf-8")
    assert Calculation(request_path=request, output_directory=tmp_path / "run", period=Period.ONE_DAY_15MIN).run() is ExitCode.FINISHED

    report = json.loads((tmp_path / "run" / "mapping_report.json").read_text(encoding="utf-8"))
    written = [entry["value"][0]["capacity_in_watt"] for entry in report["writes"] if entry["field"].endswith("cooling_points")]
    inputs = json.loads((tmp_path / "run" / "results" / "economic_inputs.json").read_text(encoding="utf-8"))
    bought = [entry["facts"]["size"] for entry in inputs["cost_facts"] if entry["subject"] == "air_conditioners"]
    replaced = [entry["size"] for entry in inputs["existing_assets"] if entry["subject"] == "air_conditioners"]
    assert (written, bought, replaced) == ([2500.0], [2.5], [3.5])

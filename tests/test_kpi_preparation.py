"""Tests for the KPI preparation arithmetic that no setup run pins down.

The KPI preparation normally exists only inside a finished post-processing run, so its edge
cases — above all the degenerate energy balances a setup can legitimately produce — are exactly
the branches an end-to-end test never steers into. The tests here build the preparation object
around its two load-bearing attributes and drive the computation directly, which is what lets a
branch like "production without any consumption" be exercised in milliseconds.

Each test states the failure mode it catches.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

import pandas as pd
import pytest
from dataclasses_json import dataclass_json

from hisim.component import CapexCostDataClass, Component, ComponentOutput, OpexCostDataClass
from hisim.component_wrapper import ComponentWrapper
from hisim.components.transformer_rectifier import Transformer, TransformerConfig
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.loadtypes import ComponentType, InandOutputType, LoadTypes, Units
from hisim.postprocessing.cost_and_emission_computation.capex_computation import CapexComputationHelperFunctions
from hisim.postprocessing.cost_and_emission_computation.opex_and_capex_cost_calculation import opex_calculation
from hisim.postprocessing.kpi_computation.kpi_preparation import KpiPreparation
from hisim.postprocessing.kpi_computation.kpi_address import KpiAddress
from hisim.postprocessing.kpi_computation.kpi_structure import KpiEntry, KpiHelperClass, KpiSource, KpiTagEnumClass
from hisim.simulationparameters import SimulationParameters


def _bare_preparation(building: str) -> KpiPreparation:
    """Builds a KPI preparation around its two load-bearing attributes, skipping the heavy init.

    ``KpiPreparation.__init__`` consumes a whole post-processing data transfer and immediately
    computes every component's KPIs, which needs a finished simulation. The computation under
    test reads only the simulation parameters and the collection dict, so the object is created
    without the constructor and given exactly those two.

    Args:
        building: The building label the computed entries are collected under.

    Returns:
        The preparation object, ready for direct method calls.
    """
    preparation = KpiPreparation.__new__(KpiPreparation)
    preparation.simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    preparation.kpi_collection_dict_unsorted = {building: {}}
    return preparation


@pytest.mark.base
def test_production_without_consumption_reports_zero_self_sufficiency() -> None:
    """Catches the zero-consumption energy balance crashing or misreporting the rate (T: #641).

    A system can produce without consuming anything the meters see — a bare generation chain
    feeding a converter, like the electrolyzer setup — and the self-sufficiency rate used to be a
    division by that zero. The guarded branch reports the rate as zero, matching the
    no-production branch, and the whole computation must finish so the other three entries are
    still written.
    """
    preparation = _bare_preparation("BUI1")
    frame = pd.DataFrame(
        {
            "total_production": [1000.0, 1000.0],
            "total_consumption": [0.0, 0.0],
            "battery_charge": [0.0, 0.0],
            "battery_discharge": [0.0, 0.0],
        }
    )

    preparation.compute_self_consumption_injection_self_sufficiency(
        result_dataframe=frame,
        electricity_production_in_kilowatt_hour=0.5,
        electricity_consumption_in_kilowatt_hour=0.0,
        building_objects_in_district="BUI1",
        kpi_tag=KpiTagEnumClass.GENERAL,
    )

    collected = preparation.kpi_collection_dict_unsorted["BUI1"]
    assert collected["Self-sufficiency rate of electricity"]["value"] == 0
    assert "Grid injection of electricity" in collected
    assert "Self-consumption of electricity" in collected
    assert "Self-consumption rate of electricity" in collected


@pytest.mark.base
def test_a_run_that_consumes_and_buys_nothing_has_no_relative_grid_demand() -> None:
    """Catches 0 kWh bought of 0 kWh consumed reported as NaN, which no golden can compare, or as a number.

    A house without residents whose air conditioner never cools in a January week consumes nothing, and its meter
    reads 0 kWh from the grid. A run that buys what it does not count as consumed still fails: that is a consumer the
    KPIs miss.
    """
    preparation = _bare_preparation("BUI1")

    relative = preparation.compute_relative_electricity_demand(
        total_electricity_consumption_in_kilowatt_hour=0.0,
        electricity_from_grid_in_kilowatt_hour=0.0,
        building_objects_in_district="BUI1",
        kpi_tag=KpiTagEnumClass.GENERAL,
    )

    assert relative is None
    assert preparation.kpi_collection_dict_unsorted["BUI1"]["Relative electricity demand from grid"]["value"] is None
    with pytest.raises(ValueError, match="should not be over 100 %"):
        preparation.compute_relative_electricity_demand(
            total_electricity_consumption_in_kilowatt_hour=1.0,
            electricity_from_grid_in_kilowatt_hour=1.8,
            building_objects_in_district="BUI1",
            kpi_tag=KpiTagEnumClass.GENERAL,
        )


@pytest.mark.base
def test_a_ratio_of_a_zero_consumption_is_emitted_without_a_value() -> None:
    """Catches a proportion of zero consumption reported as 0 % or ending the KPI run with ZeroDivisionError.

    A system that consumes no electricity, such as a house without residents whose air conditioner stays off on a
    January day, has no total for the production to be a proportion of. The ratio is undefined, so its entry is
    written with no value; a consumption above zero gives the plain percentage.
    """
    preparation = _bare_preparation("BUI1")

    preparation.compute_ratio_between_two_values_and_set_as_kpi(
        denominator_value=0.0,
        numerator_value=0.0,
        kpi_name="Ratio between total production and total consumption",
        building_objects_in_district="BUI1",
        kpi_tag=KpiTagEnumClass.GENERAL,
    )
    preparation.compute_ratio_between_two_values_and_set_as_kpi(
        denominator_value=1.0,
        numerator_value=4.0,
        kpi_name="Ratio between PV production and total consumption",
        building_objects_in_district="BUI1",
        kpi_tag=KpiTagEnumClass.GENERAL,
    )

    collected = preparation.kpi_collection_dict_unsorted["BUI1"]
    assert collected["Ratio between total production and total consumption"]["value"] is None
    assert collected["Ratio between PV production and total consumption"]["value"] == pytest.approx(25.0)


@pytest.mark.base
def test_an_undefined_relative_grid_demand_gives_an_undefined_self_sufficiency() -> None:
    """Catches the self-sufficiency of a system that consumes nothing reported as 100 %, the complement of nothing.

    The rate is 100 % minus the relative demand from the grid; when that demand is undefined (``None``, nothing
    consumed), the rate is undefined too and its entry carries no value.
    """
    preparation = _bare_preparation("BUI1")

    preparation.compute_self_sufficiency_according_to_solar_htw_berlin(
        relative_electricity_demand_in_percent=None,
        building_objects_in_district="BUI1",
        kpi_tag=KpiTagEnumClass.GENERAL,
    )

    collected = preparation.kpi_collection_dict_unsorted["BUI1"]
    assert collected["Self-sufficiency rate according to solar htw berlin"]["value"] is None


@pytest.mark.base
def test_the_total_energy_self_sufficiency_of_no_consumption_is_undefined() -> None:
    """Catches a total-energy self-sufficiency of a system without any consumption reported as a number.

    Both ways the figure is undefined return ``None``: an electricity rate that is itself undefined, and a total
    consumption of zero across electricity, gas and other fuels, which would otherwise be a ZeroDivisionError.
    """
    preparation = _bare_preparation("BUI1")

    undefined_electricity_rate = preparation.get_total_energy_self_sufficiency(
        self_sufficency_rate_for_electricity_in_percent=None,
        total_electricity_consumption_in_kwh=10.0,
        gas_demand_from_grid_in_kwh=0.0,
        total_gas_consumption_in_kwh=0.0,
        other_fuel_consumption_in_kwh=0.0,
    )
    no_consumption = preparation.get_total_energy_self_sufficiency(
        self_sufficency_rate_for_electricity_in_percent=0.0,
        total_electricity_consumption_in_kwh=0.0,
        gas_demand_from_grid_in_kwh=0.0,
        total_gas_consumption_in_kwh=0.0,
        other_fuel_consumption_in_kwh=0.0,
    )

    assert undefined_electricity_rate is None
    assert no_consumption is None


def _source(component_name: str) -> KpiSource:
    """The source a plain component of that name stamps on its KPI entries."""
    return KpiSource.for_component(ComponentID(component_name), DisplayConfig())


def _component_entry(
    name: str, value: float, component_name: str, *, tag: KpiTagEnumClass, unit: str = "kWh"
) -> KpiEntry:
    """A component KPI entry as ``Component.component_kpi_entries`` returns it: with its source.

    Args:
        name: The KPI's name.
        value: Its value.
        component_name: The plain name of the component reporting it.
        tag: Its tag; every KPI entry has one.
        unit: Its unit.
    """
    return KpiEntry(
        name=name,
        unit=unit,
        value=value,
        tag=tag,
        source=_source(component_name),
        name_of_source_component=component_name,
    )


def _keyed(entries: List[KpiEntry]) -> Dict[str, Dict]:
    """The entries as one building's collection holds them, keyed by their address."""
    return {KpiAddress.key_for(entry.name, entry.source): entry.to_dict() for entry in entries}


@pytest.mark.base
def test_a_single_component_is_qualified_too_so_no_neighbour_renames_its_keys() -> None:
    """Catches a key that depends on who else lives in the building (``kpi_address_spec.md``).

    The key used to be the bare name while one component emitted it and became qualified as soon
    as a second one did, so adding a second car renamed the first car's "Distance driven" for
    every consumer. The key is now a property of the KPI: a lone component is qualified too, and
    adding a neighbour adds a key and renames none.
    """
    alone = KpiPreparation.keyed_component_entries(
        [_component_entry("Distance driven", 42.0, "Car1", unit="km", tag=KpiTagEnumClass.CAR)]
    )
    with_a_neighbour = KpiPreparation.keyed_component_entries(
        [
            _component_entry("Distance driven", 42.0, "Car1", unit="km", tag=KpiTagEnumClass.CAR),
            _component_entry("Distance driven", 7.0, "Car2", unit="km", tag=KpiTagEnumClass.CAR),
        ]
    )

    assert list(alone) == ["Distance driven (Car1)"]
    assert set(with_a_neighbour) - set(alone) == {"Distance driven (Car2)"}
    assert with_a_neighbour["Distance driven (Car1)"] == alone["Distance driven (Car1)"]


@pytest.mark.base
def test_a_derived_kpi_keeps_its_bare_name_and_carries_no_source() -> None:
    """Catches a derived KPI (no component behind it) being qualified or given a source.

    Derived KPIs -- the General tag, the meter-derived cost totals -- are singletons per building
    and keep their bare name; their entry says ``"source": null``.
    """
    derived = KpiEntry(name="Total electricity consumption", unit="kWh", value=3.0, tag=KpiTagEnumClass.GENERAL)

    assert KpiAddress.key_for(derived.name, derived.source) == "Total electricity consumption"
    assert derived.to_dict()["source"] is None
    assert derived.to_dict()["nameOfSourceComponent"] is None


@pytest.mark.base
def test_two_components_of_different_classes_keep_both_their_kpi_entries() -> None:
    """Catches a shared KPI name across components dropping one of the two.

    The keying looks at names and sources only, never at classes, so this covers two instances
    of one class as well -- the two CHPs of the ``dynamic_components`` setup both report
    "Electrical energy produced": a gas boiler and a solar thermal system both report "Total
    thermal energy delivered", and both keep their entry under their own source.
    """
    entries = [
        _component_entry(
            "Total thermal energy delivered", 635.5, "CondensingGasBoiler", tag=KpiTagEnumClass.GAS_BOILER
        ),
        _component_entry(
            "Total thermal energy delivered", 0.0, "SolarThermalSystem", tag=KpiTagEnumClass.SOLAR_THERMAL
        ),
        _component_entry(
            "Thermal energy delivered for space heating", 542.0, "CondensingGasBoiler", tag=KpiTagEnumClass.GAS_BOILER
        ),
    ]

    keyed = KpiPreparation.keyed_component_entries(entries)

    assert keyed["Total thermal energy delivered (CondensingGasBoiler)"]["value"] == 635.5
    assert keyed["Total thermal energy delivered (SolarThermalSystem)"]["value"] == 0.0
    assert keyed["Thermal energy delivered for space heating (CondensingGasBoiler)"]["value"] == 542.0
    assert keyed["Total thermal energy delivered (SolarThermalSystem)"]["source"]["name"] == "SolarThermalSystem"
    assert "Total thermal energy delivered" not in keyed


@pytest.mark.base
def test_a_qualified_fuel_meter_entry_is_still_read_into_the_general_costs() -> None:
    """Catches qualification zeroing the general fuel costs and emissions KPIs.

    The general cost and emission KPIs read the meters' entries out of the collection, and doing
    that by collection key would miss every meter, since a component KPI's key carries its
    source: the fuel costs would silently become 0. The lookup matches the entry's own name.
    """
    building = "BUI1"
    preparation = _bare_preparation(building)
    preparation.kpi_collection_dict_unsorted[building] = {
        **_keyed(
            [
                _component_entry(name, value, "FuelMeter", unit=unit, tag=KpiTagEnumClass.FUEL_METER)
                for name, unit, value in (
                    ("OPEX - Energy costs", "EUR", 50.14),
                    ("OPEX - CO2 Footprint", "kg", 169.63),
                    ("Total energy consumption", "kWh", 605.83),
                )
            ]
        ),
        "Self-sufficiency rate according to solar htw berlin": KpiEntry(
            name="Self-sufficiency rate according to solar htw berlin", unit="%", value=50.0
        ).to_dict(),
        "Total electricity consumption": KpiEntry(
            name="Total electricity consumption", unit="kWh", value=100.0
        ).to_dict(),
    }

    preparation.read_opex_and_capex_costs_from_results(building_object=building)

    collected = preparation.kpi_collection_dict_unsorted[building]
    assert collected["Costs of other heating fuels for simulated period"]["value"] == 50.14
    assert collected["CO2 footprint of other heating fuels for simulated period"]["value"] == 169.63


@pytest.mark.base
def test_two_fuel_meters_of_one_building_both_reach_the_general_costs() -> None:
    """Catches a building's second meter being dropped from the general cost and emission KPIs.

    A building can run two meters of one tag -- an oil and a pellet meter heating it together --
    and each keeps its own entry under its source-qualified key, so both reach the cost reader.
    Assigning each value made the last meter read stand for all of them; the general KPIs are
    the sum over the meters.
    """
    building = "BUI1"
    preparation = _bare_preparation(building)
    meter_entries = _keyed(
        [
            _component_entry(name, value, source, unit=unit, tag=KpiTagEnumClass.FUEL_METER)
            for source, costs_in_euro, co2_in_kg, energy_in_kwh in (
                ("OilMeter", 50.14, 169.63, 605.83),
                ("PelletMeter", 20.0, 30.0, 100.0),
            )
            for name, unit, value in (
                ("OPEX - Energy costs", "EUR", costs_in_euro),
                ("OPEX - CO2 Footprint", "kg", co2_in_kg),
                ("Total energy consumption", "kWh", energy_in_kwh),
            )
        ]
    )
    preparation.kpi_collection_dict_unsorted[building] = {
        **meter_entries,
        "Self-sufficiency rate according to solar htw berlin": KpiEntry(
            name="Self-sufficiency rate according to solar htw berlin", unit="%", value=50.0
        ).to_dict(),
        "Total electricity consumption": KpiEntry(
            name="Total electricity consumption", unit="kWh", value=100.0
        ).to_dict(),
    }

    preparation.read_opex_and_capex_costs_from_results(building_object=building)

    collected = preparation.kpi_collection_dict_unsorted[building]
    assert collected["Costs of other heating fuels for simulated period"]["value"] == pytest.approx(70.14)
    assert collected["CO2 footprint of other heating fuels for simulated period"]["value"] == pytest.approx(199.63)


@pytest.mark.base
def test_a_component_kpi_entry_without_a_source_is_refused() -> None:
    """Catches the keying silently producing an anonymous or bare key for a component KPI.

    Every component entry is keyed by its source; an entry without one would key as its bare
    name, which is the shape of a derived KPI, and hide the defect. Refusing names the KPI so the
    component author knows what to fix.
    """
    entries = [KpiEntry(name="Electrical energy produced", unit="kWh", value=90.0)]

    with pytest.raises(ValueError, match="'Electrical energy produced' carries no source"):
        KpiPreparation.keyed_component_entries(entries)


@pytest.mark.base
def test_an_entry_whose_two_source_fields_disagree_is_refused() -> None:
    """Catches the deprecated ``name_of_source_component`` drifting from ``source.name``.

    Both are written for one release, and a reader of either must read the same component.
    """
    entry = _component_entry("Electrical energy produced", 10.0, "CHP1", tag=KpiTagEnumClass.CHP)
    entry.name_of_source_component = "CHP2"

    with pytest.raises(ValueError, match="must equal source.name"):
        KpiPreparation.keyed_component_entries([entry])


@pytest.mark.base
def test_one_source_name_with_two_addresses_is_refused() -> None:
    """Catches two entries naming one component by its name but with different addresses.

    A component has exactly one source; an entry reported on its behalf that built the source
    differently (another display name, say) would make one component two in every reader that
    filters on the source.
    """
    entries = [
        _component_entry("Electrical energy produced", 10.0, "CHP1", tag=KpiTagEnumClass.CHP),
        KpiEntry(
            name="Thermal energy produced",
            unit="kWh",
            value=5.0,
            tag=KpiTagEnumClass.CHP,
            source=KpiSource.for_component(ComponentID("CHP1"), DisplayConfig.show("Combined heat and power")),
            name_of_source_component="CHP1",
        ),
    ]

    with pytest.raises(ValueError, match="different addresses"):
        KpiPreparation.keyed_component_entries(entries)


@pytest.mark.base
def test_one_component_emitting_the_same_kpi_name_twice_is_refused() -> None:
    """Catches the one collision the source cannot resolve.

    Two entries of one component with one name key identically, so a consumer would silently
    read only the last one. That is a defect in the component's KPI method, and it has to fail
    loudly there rather than pass as a plausible-looking value.
    """
    entries = [
        _component_entry("Electrical energy produced", 10.0, "CHP1", tag=KpiTagEnumClass.CHP),
        _component_entry("Electrical energy produced", 90.0, "CHP1", tag=KpiTagEnumClass.CHP),
    ]

    with pytest.raises(ValueError, match="same KPI name twice"):
        KpiPreparation.keyed_component_entries(entries)


class _CarReportingOneKpi(Component):
    """A minimal component whose KPI method reports one entry and names no source component.

    It stands for the forty-odd components that build their KPI entries by hand: none of them
    fills in its ``source``, so a component like this one is what the base class's
    stamping has to work on. Two instances of it are two cars of one household.
    """

    def __init__(self, name: str, my_simulation_parameters: SimulationParameters) -> None:
        """Builds the component under the given runtime name, with a bare identity and config."""
        super().__init__(
            name=name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=ConfigBase(component_id=ComponentID(name)),
            my_display_config=DisplayConfig(),
        )

    def get_component_kpi_entries(self, all_outputs: List, postprocessing_results: object) -> List[KpiEntry]:
        """Reports the one KPI both instances report, without saying which instance reported it."""
        return [KpiEntry(name="Distance driven", unit="km", value=42.0, tag=KpiTagEnumClass.CAR)]


@pytest.mark.base
def test_two_instances_of_one_component_class_survive_the_whole_collection() -> None:
    """Catches the stamping and the keying being right apart but not together.

    The unit tests above key entries that already name their source, and the component library
    never fills that field in, so nothing yet proves that a real collection run keeps two cars of
    one household apart: it is the base class that stamps each entry with the component that
    produced it, and the keying that turns the stamps into distinct keys. Driving the collector
    over two wrapped instances is what shows the two halves meeting — each entry keeps its own
    key and carries the name of the instance that reported it.
    """
    simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    preparation = _bare_preparation("BUI1")
    # get_all_component_kpis reads these three beyond the two attributes the helper provides; the
    # components below answer from their own state, so the outputs and results stay empty.
    preparation.building_objects_in_district_list = ["BUI1"]
    preparation.all_outputs = []
    preparation.results = pd.DataFrame()
    wrapped = [
        ComponentWrapper(
            component=_CarReportingOneKpi(name=name, my_simulation_parameters=simulation_parameters),
            is_cachable=False,
            connect_automatically=False,
        )
        for name in ("Car1", "Car2")
    ]

    preparation.get_all_component_kpis(wrapped_components=wrapped)

    collected = preparation.kpi_collection_dict_unsorted["BUI1"]
    assert set(collected) == {"Distance driven (Car1)", "Distance driven (Car2)"}
    for car in ("Car1", "Car2"):
        entry = collected[KpiAddress.key_for("Distance driven", _source(car))]
        assert entry["nameOfSourceComponent"] == car
        assert entry["source"] == {
            "import": None,
            "instance": None,
            "path": [],
            "member": car,
            "assembly": None,
            "name": car,
            "display_name": car,
            "label": None,
        }


@dataclass_json
@dataclass
class _MaintainedDeviceConfig(ConfigBase):
    """The config of the maintained device below: the five capex fields and nothing else."""

    @classmethod
    def get_main_classname(cls):
        """Return the name used in place of a real component class name."""
        return "tests.test_kpi_preparation.MaintainedDevice"

    component_id: ComponentID
    device_co2_footprint_in_kg: Optional[float]
    investment_costs_in_euro: Optional[float]
    lifetime_in_years: Optional[float]
    maintenance_costs_in_euro_per_year: Optional[float]
    subsidy_as_percentage_of_investment_costs: Optional[float]


class _MaintainedDevice(Component):
    """A component that costs 100 EUR of maintenance a year and reports it the ordinary way.

    Its CAPEX goes through the shared helper and its OPEX maintenance through
    :meth:`Component.calc_maintenance_cost`, so the figure that ends up in the opex table is the
    one the proration rule produces -- not a number the test wrote there itself.
    """

    def __init__(self, name: str, my_simulation_parameters: SimulationParameters) -> None:
        """Builds the device with a 1000 EUR investment, a 10-year life, and 100 EUR/a upkeep."""
        super().__init__(
            name=name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=_MaintainedDeviceConfig(
                component_id=ComponentID(name),
                device_co2_footprint_in_kg=200.0,
                investment_costs_in_euro=1000.0,
                lifetime_in_years=10.0,
                maintenance_costs_in_euro_per_year=100.0,
                subsidy_as_percentage_of_investment_costs=0.0,
            ),
            my_display_config=DisplayConfig(),
        )

    @staticmethod
    def get_cost_capex(
        config: _MaintainedDeviceConfig, simulation_parameters: SimulationParameters
    ) -> CapexCostDataClass:
        """Cost the device through the central helper, config branch."""
        return CapexComputationHelperFunctions.compute_capex_costs_and_emissions(
            simulation_parameters=simulation_parameters,
            component_type=ComponentType.HEAT_PUMP,
            unit=Units.KILOWATT,
            size_of_energy_system=1.0,
            config=config,
        )

    def get_cost_opex(self, all_outputs: List, postprocessing_results: pd.DataFrame) -> OpexCostDataClass:
        """Report no energy at all, and the maintenance the capital cost data carries."""
        return OpexCostDataClass(
            opex_energy_cost_in_euro=0.0,
            opex_maintenance_cost_in_euro=self.calc_maintenance_cost(),
            co2_footprint_in_kg=0.0,
            total_consumption_in_kwh=0.0,
            loadtype=LoadTypes.ANY,
            # A tag is required rather than cosmetic: the opex writer drops any component whose
            # cost data carries a None field, and an untagged entry is exactly that.
            kpi_tag=KpiTagEnumClass.GENERAL,
        )


@pytest.mark.base
def test_the_building_maintenance_kpi_carries_the_prorated_annual_rate(tmp_path) -> None:
    """Catches the corrected maintenance not surviving the trip from the device to the KPI.

    Between the proration rule and the building-level KPI sit two boundaries the unit tests of
    either side cannot see: the opex writer puts the per-period maintenance into a named CSV
    column, and the KPI preparation reads that column back out of the "Total" row by that same
    name. A rename on one side alone, or a reader looking for the wrong column, would silently
    report zero maintenance for the whole building. Driving the writer and the reader in one
    test is what pins the two names to each other.

    One simulated day of a device with a 100 EUR/a rate is 100 EUR/a * (1/365) a = 0.27 EUR
    after the writer's rounding. The old rule, which divided by the ten-year lifetime too, would
    have put 0.03 EUR here, so the assertion tells the two rules apart.
    """
    simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    simulation_parameters.result_directory = str(tmp_path)
    device = _MaintainedDevice(name="MaintainedDevice", my_simulation_parameters=simulation_parameters)
    expected_maintenance_in_euro = round(device.calc_maintenance_cost(), 2)

    opex_calculation(
        components=[ComponentWrapper(component=device, is_cachable=False, connect_automatically=False)],
        all_outputs=[],
        postprocessing_results=pd.DataFrame(),
        simulation_parameters=simulation_parameters,
        building_objects_in_district_list=["BUI1"],
    )

    preparation = _bare_preparation("BUI1")
    preparation.simulation_parameters = simulation_parameters
    preparation.kpi_collection_dict_unsorted["BUI1"] = {
        "Self-sufficiency rate according to solar htw berlin": KpiEntry(
            name="Self-sufficiency rate according to solar htw berlin", unit="%", value=50.0
        ).to_dict(),
        "Total electricity consumption": KpiEntry(
            name="Total electricity consumption", unit="kWh", value=100.0
        ).to_dict(),
    }

    preparation.read_opex_and_capex_costs_from_results(building_object="BUI1")

    collected = preparation.kpi_collection_dict_unsorted["BUI1"]
    assert expected_maintenance_in_euro == pytest.approx(0.27)
    assert collected["Maintenance costs for simulated period"]["value"] == pytest.approx(
        expected_maintenance_in_euro
    )


class TestBatteryLosses:
    """The battery losses subtract the change of the stored energy from charged minus discharged energy."""

    @pytest.mark.base
    def test_the_losses_of_a_storage_subtract_what_it_holds_more_at_the_end(self) -> None:
        """Catches a losses formula that ignores the stored energy: 10 kWh in, 2 out, 7 kept is 1 kWh lost, not 8."""
        assert KpiHelperClass.compute_storage_losses_in_kilowatt_hour(
            charged_energy_in_kilowatt_hour=10.0,
            discharged_energy_in_kilowatt_hour=2.0,
            stored_energy_increase_in_kilowatt_hour=7.0,
        ) == pytest.approx(1.0, abs=1e-12)

    @pytest.mark.base
    def test_a_storage_that_ends_emptier_does_not_report_a_negative_loss(self) -> None:
        """Catches the energy held at the start showing up as a negative loss: 5 kWh out of 5.5 kWh held is 0.5 lost."""
        assert KpiHelperClass.compute_storage_losses_in_kilowatt_hour(
            charged_energy_in_kilowatt_hour=0.0,
            discharged_energy_in_kilowatt_hour=5.0,
            stored_energy_increase_in_kilowatt_hour=-5.5,
        ) == pytest.approx(0.5, abs=1e-12)

    @pytest.mark.base
    def test_a_negative_discharged_energy_is_refused(self) -> None:
        """Catches a signed discharge sum (negative) passed as the discharged energy, which would double the losses."""
        with pytest.raises(ValueError, match="magnitudes"):
            KpiHelperClass.compute_storage_losses_in_kilowatt_hour(
                charged_energy_in_kilowatt_hour=10.0,
                discharged_energy_in_kilowatt_hour=-2.0,
                stored_energy_increase_in_kilowatt_hour=7.0,
            )

    @pytest.mark.base
    def test_the_battery_kpis_read_the_stored_energy_column(self) -> None:
        """Catches the battery KPIs dropping the stored-energy column of the result frame.

        One hour at 60 s steps charging 10 kW (10 kWh) while the cells gain 150 Wh per step (9 kWh): the losses are
        1 kWh. Without the column, the KPI books the 9 kWh the battery holds at the end as lost.
        """
        preparation = _bare_preparation("BUI1")
        frame = pd.DataFrame(
            {
                "battery_charge": [10_000.0] * 60,
                "battery_discharge": [0.0] * 60,
                "battery_stored_energy_increase_in_watt_hour": [150.0] * 60,
            }
        )
        charged, discharged, losses = preparation.compute_battery_kpis(result_dataframe=frame)
        assert charged == pytest.approx(10.0, rel=1e-9)
        assert discharged == 0.0
        assert losses == pytest.approx(1.0, rel=1e-9)


class TestElectricityKpisReadTheDeclaredUnit:
    """The electricity KPIs convert each flagged column from the unit its output declares (hisim-50kh)."""

    @staticmethod
    def one_hour_of_transformer_output(power_in_watt: float) -> tuple[Transformer, List, pd.DataFrame]:
        """Build a standard transformer and one hour at 60 s steps of its outputs, delivering a constant power.

        Args:
            power_in_watt: The power the transformer delivers in every step, in its declared unit W.

        Returns:
            The transformer, its outputs in column order, and the result frame with one column per output: the
            delivered power, and zero in every other.
        """
        simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
        transformer = Transformer(
            my_simulation_parameters=simulation_parameters,
            config=TransformerConfig.preset_standard("StandardTransformerAndRectifier"),
        )
        outputs = list(transformer.get_outputs())
        frame = pd.DataFrame(
            {
                index: [power_in_watt if output is transformer.electricity_output else 0.0] * 60
                for index, output in enumerate(outputs)
            }
        )
        return transformer, outputs, frame

    @staticmethod
    def one_hour_of_a_kilowatt_production(power_in_kilowatt: float) -> tuple[ComponentOutput, pd.DataFrame]:
        """An output flagged as electricity production in kW, and one hour at 60 s steps of it at a constant power.

        Args:
            power_in_kilowatt: The power in every step, in kW.

        Returns:
            The output and the result frame with its one column.
        """
        output = ComponentOutput(
            object_name="KilowattProducer",
            field_name="ElectricityOutput",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.KILOWATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_PRODUCTION],
            component_id=ComponentID(name="KilowattProducer"),
        )
        return output, pd.DataFrame({0: [power_in_kilowatt] * 60})

    @pytest.mark.base
    def test_the_total_production_of_a_transformer_equals_its_delivered_energy(self) -> None:
        """Catches the general KPI and the transformer's own KPI reading its delivered power in different units.

        The transformer publishes what it delivers in W and flags it as electricity production. One hour at
        10,000 W is 10 kWh: the transformer's own KPI says so, and the general "Total electricity production" must
        agree.
        """
        transformer, outputs, frame = self.one_hour_of_transformer_output(power_in_watt=10_000.0)
        building = transformer.component_id.building_label
        preparation = _bare_preparation(building)

        filtered = preparation.filter_results_according_to_postprocessing_flags(
            all_outputs=outputs, results=frame, building_objects_in_district=building
        )
        _, total_production_in_kilowatt_hour, _, _, _ = (
            preparation.compute_electricity_consumption_and_production_and_battery_kpis(
                result_dataframe=filtered, building_objects_in_district=building, kpi_tag=KpiTagEnumClass.GENERAL
            )
        )

        delivered = {
            entry.name: entry.value
            for entry in transformer.get_component_kpi_entries(all_outputs=outputs, postprocessing_results=frame)
        }["Electrical energy delivered"]
        assert delivered == pytest.approx(10.0, rel=1e-9)
        assert total_production_in_kilowatt_hour == pytest.approx(delivered, rel=1e-9)
        assert preparation.kpi_collection_dict_unsorted[building]["Total electricity production"]["value"] == (
            pytest.approx(10.0, rel=1e-9)
        )

    @pytest.mark.base
    def test_a_kilowatt_column_is_read_in_kilowatt(self) -> None:
        """Catches the general KPI summing a kW column as watts, which reported 180.5 for 180,546 kWh delivered.

        One hour at 10 kW is 10 kWh, not the 0.01 kWh (rounded to 0.0) of the column read as 10 W.
        """
        output, frame = self.one_hour_of_a_kilowatt_production(power_in_kilowatt=10.0)
        building = output.component_id.building_label
        preparation = _bare_preparation(building)

        filtered = preparation.filter_results_according_to_postprocessing_flags(
            all_outputs=[output], results=frame, building_objects_in_district=building
        )
        _, total_production_in_kilowatt_hour, _, _, _ = (
            preparation.compute_electricity_consumption_and_production_and_battery_kpis(
                result_dataframe=filtered, building_objects_in_district=building, kpi_tag=KpiTagEnumClass.GENERAL
            )
        )

        assert total_production_in_kilowatt_hour == pytest.approx(10.0, rel=1e-9)

    @pytest.mark.base
    def test_a_watt_column_and_a_kilowatt_column_each_keep_their_own_factor(self) -> None:
        """Catches the unit factors being applied to the wrong columns when W and kW outputs are summed together.

        A PV-flagged output in W comes first and a producer's output in kW after it, as in a run where both
        feed the grid. Each column must be scaled by its own factor before the sum: 2000 W plus 10 kW is 12 kW,
        so one hour gives 12 kWh. Factors swapped or shifted by one column would give 2,000,010 W or 20 kW.
        """
        kilowatt_output, kilowatt_frame = self.one_hour_of_a_kilowatt_production(power_in_kilowatt=10.0)
        pv_output_in_watt = ComponentOutput(
            object_name="PhotovoltaicStandIn",
            field_name="ElectricityOutput",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_PRODUCTION, ComponentType.PV],
            component_id=kilowatt_output.component_id,
        )
        outputs = [pv_output_in_watt, kilowatt_output]
        frame = pd.DataFrame({0: [2000.0] * 60, 1: kilowatt_frame[0].tolist()})
        building = kilowatt_output.component_id.building_label
        preparation = _bare_preparation(building)

        filtered = preparation.filter_results_according_to_postprocessing_flags(
            all_outputs=outputs, results=frame, building_objects_in_district=building
        )
        _, total_production_in_kilowatt_hour, _, _, _ = (
            preparation.compute_electricity_consumption_and_production_and_battery_kpis(
                result_dataframe=filtered, building_objects_in_district=building, kpi_tag=KpiTagEnumClass.GENERAL
            )
        )

        expected_in_kilowatt_hour = (2000.0 + 1000.0 * 10.0) / 1000.0
        assert filtered["total_production"].tolist() == pytest.approx([2000.0 + 1000.0 * 10.0] * 60, rel=1e-12)
        assert filtered["pv_production"].tolist() == pytest.approx([2000.0] * 60, rel=1e-12)
        assert total_production_in_kilowatt_hour == pytest.approx(expected_in_kilowatt_hour, rel=1e-9)
        assert preparation.kpi_collection_dict_unsorted[building]["Total electricity production"]["value"] == (
            pytest.approx(expected_in_kilowatt_hour, rel=1e-9)
        )

    @pytest.mark.base
    def test_a_flagged_output_in_a_unit_without_a_conversion_is_refused(self) -> None:
        """Catches a flagged column in an unexpected unit, here kWh, being summed as watts without notice."""
        output, frame = self.one_hour_of_a_kilowatt_production(power_in_kilowatt=10.0)
        output.unit = Units.KWH
        building = output.component_id.building_label
        preparation = _bare_preparation(building)
        with pytest.raises(ValueError, match="no conversion to W"):
            preparation.filter_results_according_to_postprocessing_flags(
                all_outputs=[output], results=frame, building_objects_in_district=building
            )


class TestSelfSufficiencyWithinRounding:
    """The self-sufficiency rate is at most 100 %, and only the consumption's rounding may push it above."""

    @pytest.mark.base
    def test_a_rate_up_to_100_percent_is_returned_as_it_is(self) -> None:
        """Catches the bound changing a rate it has no reason to touch."""
        assert KpiPreparation.self_sufficiency_within_rounding(99.5, 199.0, 200.0) == 99.5
        assert KpiPreparation.self_sufficiency_within_rounding(100.0, 200.0, 200.0) == 100.0

    @pytest.mark.base
    def test_a_rate_above_100_percent_by_the_rounding_of_the_consumption_is_100_percent(self) -> None:
        """Catches a run whose production covers its consumption in every step failing on the rounded consumption.

        5,272,971.74 kWh self-consumed against the consumption rounded down to 5,272,971.7 kWh is 100.0000008 %.
        """
        rate = 100 * 5_272_971.74 / 5_272_971.7
        assert rate > 100
        assert KpiPreparation.self_sufficiency_within_rounding(rate, 5_272_971.74, 5_272_971.7) == 100.0

    @pytest.mark.base
    def test_a_self_consumption_beyond_the_consumption_by_more_than_its_rounding_is_refused(self) -> None:
        """Catches the bound hiding a self-consumption that exceeds the consumption: a fault of the computation."""
        with pytest.raises(ValueError, match="should not be over 100 %"):
            KpiPreparation.self_sufficiency_within_rounding(100 * 201.0 / 200.0, 201.0, 200.0)


class TestANegativeProductionIsConsumption:
    """A producer's negative output, such as a PV inverter's draw at night, counts as consumption in the KPIs."""

    @pytest.mark.base
    def test_the_night_draw_of_a_pv_system_counts_as_consumption_and_not_as_injection(self) -> None:
        """Catches the KPI filter clipping a producer's negative output away, which the meter nets and the KPIs dropped.

        Two steps of one hour: a PV system producing 10,000 W and then drawing 100 W at night, a wind turbine drawing
        50 W at night, a household of 2,000 W, and a battery discharging 2,150 W at night (stored energy drops
        2,150 Wh, zero loss). The meter sees 8.0 kWh export in step 1 and 0 kWh at night because the battery covers
        the household and both producer draws. The real KPI methods must book 4.2 kWh total consumption (4.15 rounded
        to 1 decimal, vs 4.0 if producer draws were clipped) and 8.0 kWh grid injection (vs 8.15 -> 8.2 if clipped).
        """
        pv = ComponentOutput(
            object_name="PVSystem",
            field_name="ElectricityOutput",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_PRODUCTION, ComponentType.PV],
            component_id=ComponentID(name="PVSystem"),
        )
        wind = ComponentOutput(
            object_name="WindTurbine",
            field_name="ElectricityOutput",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_PRODUCTION, ComponentType.WINDTURBINE],
            component_id=ComponentID(name="WindTurbine"),
        )
        household = ComponentOutput(
            object_name="UTSPConnector",
            field_name="ElectricalPowerConsumption",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            component_id=ComponentID(name="UTSPConnector"),
        )
        battery_power = ComponentOutput(
            object_name="Battery",
            field_name="AcBatteryPowerUsed",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.CHARGE_DISCHARGE, ComponentType.BATTERY],
            component_id=ComponentID(name="Battery"),
        )
        battery_stored = ComponentOutput(
            object_name="Battery",
            field_name="StoredEnergyIncrease",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT_HOUR,
            postprocessing_flag=[InandOutputType.STORED_ENERGY_INCREASE, ComponentType.BATTERY],
            component_id=ComponentID(name="Battery"),
        )
        building = pv.building_label
        preparation = _bare_preparation(building)
        preparation.simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        frame = pd.DataFrame(
            {
                0: [10000.0, -100.0],
                1: [0.0, -50.0],
                2: [2000.0, 2000.0],
                3: [0.0, -2150.0],
                4: [0.0, -2150.0],
            }
        )

        filtered = preparation.filter_results_according_to_postprocessing_flags(
            all_outputs=[pv, wind, household, battery_power, battery_stored],
            results=frame,
            building_objects_in_district=building,
        )

        assert list(filtered["total_production"]) == [10000.0, 0.0]
        assert list(filtered["pv_production"]) == [10000.0, 0.0]
        assert list(filtered["total_consumption"]) == [2000.0, 2150.0]
        assert list(filtered["battery_discharge"]) == [0.0, 2150.0]

        (
            total_consumption_kwh,
            _building_consumption_kwh,
            total_production_kwh,
            _battery_charge_kwh,
            _battery_discharge_kwh,
        ) = preparation.compute_electricity_consumption_and_production_and_battery_kpis(
            result_dataframe=filtered,
            building_objects_in_district=building,
            kpi_tag=KpiTagEnumClass.GENERAL,
        )
        preparation.compute_self_consumption_injection_self_sufficiency(
            result_dataframe=filtered,
            electricity_production_in_kilowatt_hour=total_production_kwh,
            electricity_consumption_in_kilowatt_hour=total_consumption_kwh,
            building_objects_in_district=building,
            kpi_tag=KpiTagEnumClass.GENERAL,
        )

        collected = preparation.kpi_collection_dict_unsorted[building]
        assert collected["Total electricity consumption"]["value"] == pytest.approx(4.2, abs=1e-9)
        assert collected["Grid injection of electricity"]["value"] == pytest.approx(8.0, abs=1e-9)

    @pytest.mark.base
    def test_negative_building_production_also_counts_in_building_consumption(self) -> None:
        """Catches district-level building_consumption dropping negative BUILDINGS production while total_consumption adds it."""
        building_surplus = ComponentOutput(
            object_name="DistrictMeter",
            field_name="SurplusUnusedFromBuildingEMSOutput",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_PRODUCTION, ComponentType.BUILDINGS],
            component_id=ComponentID(name="DistrictMeter"),
        )
        building_load = ComponentOutput(
            object_name="DistrictMeter",
            field_name="BuildingLoad",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED, ComponentType.BUILDINGS],
            component_id=ComponentID(name="DistrictMeter"),
        )
        building = building_surplus.building_label
        preparation = _bare_preparation(building)
        preparation.simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        frame = pd.DataFrame({0: [500.0, -25.0], 1: [100.0, 100.0]})

        filtered = preparation.filter_results_according_to_postprocessing_flags(
            all_outputs=[building_surplus, building_load],
            results=frame,
            building_objects_in_district=building,
        )

        assert list(filtered["building_production"]) == [500.0, 0.0]
        assert list(filtered["building_consumption"]) == [100.0, 125.0]

    @pytest.mark.base
    def test_unpaired_battery_standby_is_refused_and_battery_charge_never_goes_negative(self) -> None:
        """Catches STANDBY_CONSUMPTION without CHARGE_DISCHARGE, or standby exceeding positive charging power."""
        standby_only = ComponentOutput(
            object_name="OrphanBattery",
            field_name="StandbyPowerInWatt",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.STANDBY_CONSUMPTION, ComponentType.BATTERY],
            component_id=ComponentID(name="OrphanBattery"),
        )
        building = standby_only.building_label
        preparation = _bare_preparation(building)
        preparation.simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        with pytest.raises(ValueError, match="OrphanBattery"):
            preparation.filter_results_according_to_postprocessing_flags(
                all_outputs=[standby_only],
                results=pd.DataFrame({0: [16.0]}),
                building_objects_in_district=building,
            )

        charge = ComponentOutput(
            object_name="Battery",
            field_name="AcBatteryPowerUsed",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.CHARGE_DISCHARGE, ComponentType.BATTERY],
            component_id=ComponentID(name="Battery"),
        )
        stored = ComponentOutput(
            object_name="Battery",
            field_name="StoredEnergyIncrease",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT_HOUR,
            postprocessing_flag=[InandOutputType.STORED_ENERGY_INCREASE, ComponentType.BATTERY],
            component_id=ComponentID(name="Battery"),
        )
        standby = ComponentOutput(
            object_name="Battery",
            field_name="StandbyPowerInWatt",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.STANDBY_CONSUMPTION, ComponentType.BATTERY],
            component_id=ComponentID(name="Battery"),
        )
        filtered = preparation.filter_results_according_to_postprocessing_flags(
            all_outputs=[charge, stored, standby],
            results=pd.DataFrame({0: [10.0], 1: [0.0], 2: [16.0]}),
            building_objects_in_district=building,
        )
        assert list(filtered["battery_charge"]) == [0.0]

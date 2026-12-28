"""Tests for the KPI preparation arithmetic that no setup run pins down.

The KPI preparation normally exists only inside a finished post-processing run, so its edge
cases — above all the degenerate energy balances a setup can legitimately produce — are exactly
the branches an end-to-end test never steers into. The tests here build the preparation object
around its two load-bearing attributes and drive the computation directly, which is what lets a
branch like "production without any consumption" be exercised in milliseconds.

Each test states the failure mode it catches.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Dict, List

import pandas as pd
import pytest

from hisim.component import Component, ComponentOutput
from hisim.components.transformer_rectifier import Transformer, TransformerConfig
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.contracts.kpi_address import KpiAddress
from hisim.contracts.kpi_structure import KpiEntry, KpiHelperClass, KpiSource, KpiTagEnumClass
from hisim.loadtypes import ComponentType, InandOutputType, LoadTypes, Units
from hisim.postprocessing.kpi_computation.kpi_preparation import KpiPreparation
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
def test_production_without_consumption_computes_injection_and_self_consumption() -> None:
    """Catches a zero-consumption energy balance crashing self-consumption and grid-injection KPIs (T: #641).

    A system can produce without consuming anything the meters see — a bare generation chain
    feeding a converter, like the electrolyzer setup. 1 kW over two minutes is then all injected
    and nothing of it self-consumed.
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

    preparation.compute_self_consumption_and_injection(
        result_dataframe=frame,
        electricity_production_in_kilowatt_hour=1 / 30,
        building_objects_in_district="BUI1",
        kpi_tag=KpiTagEnumClass.GENERAL,
    )

    collected = preparation.kpi_collection_dict_unsorted["BUI1"]
    assert collected["Grid injection of electricity"]["value"] == pytest.approx(1 / 30, abs=1e-12)
    assert collected["Self-consumption of electricity"]["value"] == 0.0
    assert collected["Self-consumption rate of electricity"]["value"] == 0.0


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
def test_a_self_sufficiency_over_100_percent_is_refused() -> None:
    """Catches a negative grid import, here -1 % of the consumption, published as a self-sufficiency of 101 %."""
    with pytest.raises(ValueError, match="self-sufficiency rate should not be over 100 %"):
        _bare_preparation("BUI1").compute_self_sufficiency_according_to_solar_htw_berlin(
            relative_electricity_demand_in_percent=-1.0, building_objects_in_district="BUI1", kpi_tag=KpiTagEnumClass.GENERAL
        )


@pytest.mark.base
def test_the_electricity_meters_are_found_by_their_tag_and_added_up() -> None:
    """Catches a meter with a name of its own being overlooked, one of two meters dropped, and a gas meter read as one."""
    preparation = _bare_preparation("BUI1")
    electricity, gas = KpiTagEnumClass.ELECTRICITY_METER, KpiTagEnumClass.GAS_METER
    assert preparation.get_electricity_to_and_from_grid_from_electricity_meter("BUI1") == (None, None)

    preparation.kpi_collection_dict_unsorted["BUI1"] = _keyed(
        [
            _component_entry("Total energy from grid", 40.0, "meter", unit="kWh", tag=electricity),
            _component_entry("Total energy to grid", 5.0, "meter", unit="kWh", tag=electricity),
            _component_entry("Total energy from grid", 2.0, "ElectricityMeter", unit="kWh", tag=electricity),
            _component_entry("Total energy from grid", 900.0, "GasMeter", unit="kWh", tag=gas),
        ]
    )
    assert preparation.get_electricity_to_and_from_grid_from_electricity_meter("BUI1") == (42.0, 5.0)


@pytest.mark.base
def test_the_total_energy_self_sufficiency_of_no_consumption_is_undefined() -> None:
    """Catches a total-energy self-sufficiency of a system without any consumption reported as a number.

    Both ways the figure is undefined return ``None``: electricity is consumed and its rate is undefined, or the total
    consumption is zero across electricity, gas and other fuels, which would otherwise be a ZeroDivisionError.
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


@pytest.mark.base
@pytest.mark.parametrize("electricity_consumption_in_kwh", [0.0, -1e-12])
def test_a_house_without_electricity_consumption_keeps_the_self_sufficiency_of_its_gas(electricity_consumption_in_kwh: float) -> None:
    """Catches the electricity rate, undefined at 0 kWh or a rounding residue below it, taking the known 50 % of the gas with it."""
    assert _bare_preparation("BUI1").get_total_energy_self_sufficiency(
        self_sufficency_rate_for_electricity_in_percent=None,
        total_electricity_consumption_in_kwh=electricity_consumption_in_kwh,
        gas_demand_from_grid_in_kwh=50.0,
        total_gas_consumption_in_kwh=100.0,
        other_fuel_consumption_in_kwh=0.0,
    ) == pytest.approx(50.0)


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
def test_every_meter_of_a_building_is_read_into_the_purchased_energy() -> None:
    """Catches a meter that is not found because the key of its KPI names the meter, and a figure read from the wrong KPI.

    The meters are read, not checked against each other. 100 kWh of electricity are used, half of it stated as own, with 200 kWh
    of gas and 100 kWh of oil; the meters say that 40, 150 and 100 kWh were bought. So 40 + 150 + 100 kWh are bought, and
    (50 % of 100 + 25 % of 200 + 0 % of 100) / 400 kWh = 25 % of the building's energy is its own.
    """
    building = "BUI1"
    preparation = _bare_preparation(building)
    preparation.kpi_collection_dict_unsorted[building] = {
        **_keyed(
            [
                _component_entry("Total energy from grid", 40.0, "ElectricityMeter", unit="kWh", tag=KpiTagEnumClass.ELECTRICITY_METER),
                _component_entry("Total gas demand from grid", 150.0, "GasMeter", unit="kWh", tag=KpiTagEnumClass.GAS_METER),
                _component_entry("Total gas consumption", 200.0, "GasMeter", unit="kWh", tag=KpiTagEnumClass.GAS_METER),
                _component_entry("Total energy consumption", 100.0, "OilMeter", unit="kWh", tag=KpiTagEnumClass.FUEL_METER),
            ]
        ),
        "Self-sufficiency rate according to solar htw berlin": KpiEntry(
            name="Self-sufficiency rate according to solar htw berlin", unit="%", value=50.0
        ).to_dict(),
        "Total electricity consumption": KpiEntry(
            name="Total electricity consumption", unit="kWh", value=100.0
        ).to_dict(),
    }

    preparation.compute_purchased_energy_and_self_sufficiency(building_object=building)

    collected = preparation.kpi_collection_dict_unsorted[building]
    assert collected["Purchased energy consumption for simulated period"]["value"] == pytest.approx(290.0)
    assert collected["Total energy self-suffiency rate"]["value"] == pytest.approx(25.0)


@pytest.mark.base
def test_two_fuel_meters_of_one_building_both_reach_the_purchased_energy() -> None:
    """Catches a building's second meter being dropped from the purchased-energy KPI.

    A building can run two meters of one tag -- an oil and a pellet meter heating it together --
    and each keeps its own entry under its source-qualified key, so both reach the reader.
    Assigning each value made the last meter read stand for all of them; the general KPI is
    the sum over the meters.
    """
    building = "BUI1"
    preparation = _bare_preparation(building)
    meter_entries = _keyed(
        [
            _component_entry("Total energy consumption", energy_in_kwh, source, unit="kWh", tag=KpiTagEnumClass.FUEL_METER)
            for source, energy_in_kwh in (
                ("OilMeter", 605.83),
                ("PelletMeter", 100.0),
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

    preparation.compute_purchased_energy_and_self_sufficiency(building_object=building)

    collected = preparation.kpi_collection_dict_unsorted[building]
    assert collected["Purchased energy consumption for simulated period"]["value"] == pytest.approx(705.83)
    assert collected["Total energy self-suffiency rate"]["value"] == pytest.approx(50.0 * 100.0 / 805.83, abs=0.005)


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
            source=KpiSource.for_component(ComponentID("CHP1"), DisplayConfig(pretty_name="Combined heat and power")),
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
def test_kpis_that_were_never_calculated_are_refused() -> None:
    """Catches a run record without KPI entries being read as a system whose components report no KPIs."""
    simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    preparation = _bare_preparation("BUI1")
    preparation.building_objects_in_district_list = ["BUI1"]
    unfrozen = _CarReportingOneKpi(name="Car1", my_simulation_parameters=simulation_parameters).run_record()

    with pytest.raises(ValueError, match="Car1 were never calculated"):
        preparation.get_all_component_kpis(component_records=[unfrozen])
    preparation.get_all_component_kpis(component_records=[replace(unfrozen, kpi_entries=())])
    assert not preparation.kpi_collection_dict_unsorted["BUI1"]


@pytest.mark.base
def test_two_instances_of_one_component_class_survive_the_whole_collection() -> None:
    """Catches the stamping and the keying being right apart but not together.

    The unit tests above key entries that already name their source, and the component library
    never fills that field in, so nothing yet proves that a real collection run keeps two cars of
    one household apart: it is the base class that stamps each entry with the component that
    produced it, and the keying that turns the stamps into distinct keys. Driving the collector
    over the records of two instances is what shows the two halves meeting — each entry keeps its own
    key and carries the name of the instance that reported it.
    """
    simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    preparation = _bare_preparation("BUI1")
    # The components below answer from their own state, so the outputs and results stay empty.
    preparation.building_objects_in_district_list = ["BUI1"]
    component_records = [
        _CarReportingOneKpi(name=name, my_simulation_parameters=simulation_parameters).run_record(
            all_outputs=[], postprocessing_results=pd.DataFrame(), include_kpis=True
        )
        for name in ("Car1", "Car2")
    ]

    preparation.get_all_component_kpis(component_records=component_records)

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
    def test_the_losses_of_every_step_follow_the_same_rule(self) -> None:
        """Catches a rule for steps apart from the one for runs: 2 kWh in, 1.5 kept lose 0.5; 1 kWh out of 1.2 loses 0.2."""
        losses = KpiHelperClass.compute_storage_losses_in_kilowatt_hour(
            charged_energy_in_kilowatt_hour=pd.Series([2.0, 0.0]),
            discharged_energy_in_kilowatt_hour=pd.Series([0.0, 1.0]),
            stored_energy_increase_in_kilowatt_hour=pd.Series([1.5, -1.2]),
        )
        assert list(losses) == pytest.approx([0.5, 0.2], abs=1e-12)
        with pytest.raises(ValueError, match="magnitudes"):
            KpiHelperClass.compute_storage_losses_in_kilowatt_hour(
                charged_energy_in_kilowatt_hour=pd.Series([2.0, 0.0]),
                discharged_energy_in_kilowatt_hour=pd.Series([0.0, -1.0]),
                stored_energy_increase_in_kilowatt_hour=pd.Series([1.5, -1.2]),
            )

    @pytest.mark.base
    def test_the_standby_is_taken_out_of_the_charging_power(self) -> None:
        """Catches standby booked as charging: 2000 W and an idle battery's 4 W, with 4 W of standby, charge 2000 W."""
        charging, discharging = KpiHelperClass.battery_charging_and_discharging_power_in_watt(
            pd.DataFrame({"A": [2000.0, 4.0, -1000.0], "B": [4.0, 4.0, -500.0]}), pd.Series([4.0, 8.0, 0.0])
        )
        assert list(charging) == [2000.0, 0.0, 0.0]
        assert list(discharging) == [0.0, 0.0, 1500.0]

    @pytest.mark.base
    def test_rounding_makes_no_charging_power_negative(self) -> None:
        """Catches a charging power below 0, or a refusal, where the standby exceeds the power by the rounding of floats."""
        charging, _ = KpiHelperClass.battery_charging_and_discharging_power_in_watt(
            pd.DataFrame({"A": [0.1], "B": [0.2]}), pd.Series([0.1 + 0.2 + 1e-16 * 4])
        )
        assert list(charging) == [0.0]

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("power_in_watt", "standby_in_watt", "index", "message"),
        [
            ([100.0, 100.0], [0.0, -50.0], [0, 1], r"in step 1 it is -50.0 W of 100.0 W"),
            ([100.0, 8.0], [0.0, 20.0], [0, 1], r"in step 1 it is 20.0 W of 8.0 W"),
            ([100.0, -500.0], [0.0, 4.0], [0, 1], r"in step 1 it is 4.0 W of 0.0 W"),
            ([100.0, float("nan")], [0.0, 0.0], [0, 1], r"in step 1 it is 0.0 W of nan W"),
            ([100.0, 100.0], [0.0, 0.0], [1, 2], "not given for the same steps"),
        ],
    )
    def test_a_standby_that_is_no_part_of_the_power_is_refused(
        self, power_in_watt: List[float], standby_in_watt: List[float], index: List[int], message: str
    ) -> None:
        """Catches a negative standby raising the charging, one too large hidden as 0 W, and steps that do not match."""
        with pytest.raises(ValueError, match=message):
            KpiHelperClass.battery_charging_and_discharging_power_in_watt(
                pd.DataFrame({"A": power_in_watt}), pd.Series(standby_in_watt, index=index)
            )

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("charging_in_watt", "index", "seconds", "message"),
        [
            ([3000.0, -1000.0], [0, 1], 1800, "the lowest is -1000.0 W"),
            ([3000.0, float("nan")], [0, 1], 1800, "at least 0 in every step"),
            ([3000.0, 0.0], [1, 2], 1800, "not given for the same steps"),
            ([3000.0, 0.0], [0, 1], 0, "longer than 0 s"),
        ],
    )
    def test_powers_that_give_no_energy_are_refused(
        self, charging_in_watt: List[float], index: List[int], seconds: int, message: str
    ) -> None:
        """Catches a signed power whose sum is still positive, steps that do not match, and a time step of 0 s."""
        with pytest.raises(ValueError, match=message):
            KpiHelperClass.battery_energies_in_kilowatt_hour(
                charging_power_in_watt=pd.Series(charging_in_watt, index=index),
                discharging_power_in_watt=pd.Series([0.0, 0.0], index=index),
                stored_energy_increase_in_watt_hour=pd.Series([500.0, 0.0]),
                time_resolution_in_seconds=seconds,
            )

    @pytest.mark.base
    def test_what_a_producer_draws_is_not_less_production(self) -> None:
        """Catches one array's night draw taken off another's generation: 2000 W beside -10 W are 2000 W."""
        generated = KpiHelperClass.generated_power_in_watt(pd.DataFrame({"A": [2000.0, -10.0], "B": [-10.0, -10.0]}, index=[5, 6]))
        assert generated.to_dict() == {5: 2000.0, 6: 0.0}
        assert KpiHelperClass.generated_power_in_watt(pd.DataFrame(index=[5, 6])).to_dict() == {5: 0.0, 6: 0.0}

    @pytest.mark.base
    def test_an_output_is_found_by_component_name_and_unit(self) -> None:
        """Catches the column of another component, of another output or in another unit, and one of two that are the same."""
        def output(component_name: str, field_name: str, unit: Units) -> ComponentOutput:
            return ComponentOutput(component_name, field_name, LoadTypes.ELECTRICITY, unit, component_id=ComponentID(component_name))

        outputs = [output("A", "Power", Units.WATT), output("B", "Energy", Units.WATT), output("B", "Power", Units.WATT)]
        results = pd.DataFrame([[1.0, 2.0, 3.0]])

        def series(among: List[ComponentOutput], unit: Units) -> List[float]:
            return list(
                KpiHelperClass.output_series(all_outputs=among, results=results, component_name="B", field_name="Power", unit=unit)
            )

        assert series(outputs, Units.WATT) == [3.0]
        with pytest.raises(ValueError, match="Power in kW once; the run has it 0 times"):
            series(outputs, Units.KILOWATT)
        with pytest.raises(ValueError, match="Power in W once; the run has it 2 times"):
            series([outputs[2], outputs[1], outputs[2]], Units.WATT)

    @pytest.mark.base
    def test_the_energies_of_a_battery_come_from_its_powers_and_stored_energy(self) -> None:
        """Catches a wrong time step or a dropped stored energy: 2 kWh in, 1 kWh out and 0.75 kWh kept lose 0.25 kWh."""
        assert KpiHelperClass.battery_energies_in_kilowatt_hour(
            charging_power_in_watt=pd.Series([4000.0, 0.0]),
            discharging_power_in_watt=pd.Series([0.0, 2000.0]),
            stored_energy_increase_in_watt_hour=pd.Series([1900.0, -1150.0]),
            time_resolution_in_seconds=1800,
        ) == pytest.approx((2.0, 1.0, 0.25), abs=1e-12)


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

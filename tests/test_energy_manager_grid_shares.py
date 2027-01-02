"""The energy manager's KPIs of the electricity each load takes from the grid add up to its grid import."""

from typing import Dict, List, cast

import pandas as pd
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.controller_l2_energy_management_system.grid_shares import GridShares
from hisim.config import ComponentID, DisplayConfig
from tests import test_controller_l2_energy_management_system as rig


@pytest.mark.base
def test_an_offered_participant_leaves_uncovered_what_its_draw_exceeds_the_offer_by() -> None:
    """Catches the car's or the battery's uncovered draw read off the offer's sign, as for the other consumers.

    Offered 3,000 W and drawing 11,000 W the car leaves 8,000 W uncovered; offered 5,000 W and drawing 4,000 W
    nothing; offered a deficit of -2,000 W and drawing 11,000 W all 11,000 W. A discharging battery leaves nothing.
    """
    uncovered_in_watt = GridShares.offered_participant_uncovered_draw_in_watt(
        surplus_offered_in_watt=pd.Series([3000.0, 5000.0, -2000.0, 0.0, -2000.0]),
        realized_draw_in_watt=pd.Series([11000.0, 4000.0, 11000.0, 0.0, -1500.0]),
    )

    assert uncovered_in_watt.tolist() == [8000.0, 0.0, 11000.0, 0.0, 0.0]
    with pytest.raises(ValueError, match="same steps"):
        GridShares.offered_participant_uncovered_draw_in_watt(
            surplus_offered_in_watt=pd.Series([1.0]), realized_draw_in_watt=pd.Series([1.0, 2.0])
        )


@pytest.mark.base
def test_the_grid_import_is_split_in_proportion_to_the_uncovered_draws() -> None:
    """Catches the battery's share left in the loads' grid electricity.

    With 300 W and 100 W uncovered, an import of 400 W (no battery) is theirs whole, an import of 200 W is split into
    150 W and 50 W, and a balanced or exporting house gives 0 W, as does a step in which nothing is uncovered. An
    import of 900 W, of which 500 W are for something else, leaves the loads at their 300 W and 100 W.
    """
    first_in_watt, second_in_watt = GridShares.shares_of_grid_import_in_watt(
        grid_balance_in_watt=pd.Series([-400.0, -200.0, 0.0, 50.0, 0.0, -900.0]),
        uncovered_draws_in_watt=[pd.Series([300.0, 300.0, 300.0, 300.0, 0.0, 300.0]), pd.Series([100.0, 100.0, 100.0, 100.0, 0.0, 100.0])],
    )

    assert first_in_watt.tolist() == [300.0, 150.0, 0.0, 0.0, 0.0, 300.0]
    assert second_in_watt.tolist() == [100.0, 50.0, 0.0, 0.0, 0.0, 100.0]
    assert GridShares.shares_of_grid_import_in_watt(pd.Series([-400.0]), []) == []


@pytest.mark.base
def test_a_result_column_is_found_by_the_global_index_and_refused_without_one() -> None:
    """Catches an output that was never registered: its index -1 would read the last column without a word."""
    outputs = [
        cp.ComponentOutput("Device", name, lt.LoadTypes.ELECTRICITY, lt.Units.WATT, output_description="a power", component_id=ComponentID("Device"))
        for name in ("First", "Second")
    ]
    outputs[0].global_index = 0
    results = pd.DataFrame({"First": [1.0, 2.0], "Second": [3.0, 4.0]})

    assert GridShares.result_column_in_watt(outputs[0], outputs, results).tolist() == [1.0, 2.0]
    with pytest.raises(ValueError, match="global index"):
        GridShares.result_column_in_watt(outputs[1], outputs, results)


@pytest.mark.base
def test_the_car_grid_kpi_reads_the_draw_beside_the_offer() -> None:
    """Catches the car's grid KPI computed from the offer alone.

    Over two 15-minute steps the car is offered 3,000 W and 0 W and draws 11,000 W in both, which leaves 8,000 W and
    11,000 W to the grid, 4.75 kWh. The negative part of the offer alone would book nothing.
    """
    manager = rig._energy_manager()  # pylint: disable=protected-access
    dispatch_output = manager.add_component_output(
        source_output_name="DispatchToL1EVChargeControl_1_",
        source_tags=[lt.ComponentType.CAR_BATTERY, lt.InandOutputType.ELECTRICITY_TARGET],
        source_weight=5,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        output_description="Surplus offered to the car. ",
    )
    car_output = rig._wire_measured_participant(  # pylint: disable=protected-access
        manager, "L1EVChargeControl_1", lt.ComponentType.CAR_BATTERY, 5
    )
    balance_output = manager.total_electricity_to_or_from_grid
    # The draw's column comes before the offer's, so the KPI finds it by its global index, not by its place.
    all_outputs = [car_output, dispatch_output, balance_output]
    for index, output in enumerate(all_outputs):
        output.global_index = index
    results = pd.DataFrame(
        {"draw": [11000.0, 11000.0], "offer": [3000.0, 0.0], "balance": [-8000.0, -11000.0]}
    )

    kpi_entries = manager.component_kpi_entries(all_outputs=all_outputs, postprocessing_results=results)

    assert {entry.name: entry.value for entry in kpi_entries} == {
        "Electric car electricity consumption from grid": pytest.approx(4.75)
    }


@pytest.mark.base
def test_the_surplus_controller_of_a_district_takes_nothing_of_the_loads_import() -> None:
    """Catches the residents' grid electricity halved by a district's request that the house never imported.

    Without surplus the manager sends the district's controller minus its 1,000 W and leaves them out of its balance:
    the import of 1,000 W is the residents' alone. With 300 W of surplus it counts them, and of the 1,200 W imported
    the residents take the 500 W they draw.
    """
    manager = rig._energy_manager()  # pylint: disable=protected-access
    all_outputs = []
    for weight, (name, component_type) in enumerate(
        {"District": lt.ComponentType.SURPLUS_CONTROLLER_DISTRICT, "Household": lt.ComponentType.RESIDENTS}.items(), start=1
    ):
        all_outputs.append(
            manager.add_component_output(
                source_output_name=f"DispatchTo{name}", source_tags=[component_type, lt.InandOutputType.ELECTRICITY_TARGET],
                source_weight=weight, source_load_type=lt.LoadTypes.ELECTRICITY, source_unit=lt.Units.WATT, output_description="What is left. ",
            )
        )
        rig._wire_measured_participant(manager, name, component_type, weight)  # pylint: disable=protected-access
    all_outputs.append(manager.total_electricity_to_or_from_grid)
    for index, output in enumerate(all_outputs):
        output.global_index = index
    results = pd.DataFrame({"district": [-1000.0, -700.0], "residents": [-1000.0, -500.0], "balance": [-1000.0, -1200.0]})

    kpi_entries = manager.component_kpi_entries(all_outputs=all_outputs, postprocessing_results=results)

    assert {entry.name: entry.value for entry in kpi_entries if entry.unit == "kWh"} == {
        "Residents' electricity consumption from grid": pytest.approx(0.375)
    }


class TestSharesOfAHouse:
    """The KPIs of a manager that dispatched a few steps itself: a heat pump, an air conditioner, PV and a battery."""

    @staticmethod
    def energies_in_watt_steps(steps: List[Dict[str, float]], with_battery: bool) -> Dict[str, float]:
        """Dispatch the steps and return the grid KPIs by name, in W summed over the steps, and the import as "import".

        Args:
            steps: For each step the power in W of ``pv``, ``air_conditioner``, ``heat_pump`` and ``battery``.
            with_battery: Whether the house has a battery.

        Returns:
            The KPIs as the sum of the power over the steps, and the manager's grid import counted the same way.
        """
        manager, participants = rig.TestSurplusHysteresis.manager_with_pv_and_heat_pump_outputs()
        sources = {"pv": participants.pv, "heat_pump": participants.heat_pump}
        sources["air_conditioner"] = rig._wire_measured_signal(  # pylint: disable=protected-access
            manager, "AirConditioner", "ElectricalPowerConsumption", [lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED]
        )
        if with_battery:
            rig.TestSurplusHysteresis.wire_battery(manager, participants)
            assert participants.battery is not None
            participants.battery.display_config = DisplayConfig()
            sources["battery"] = participants.battery
        all_outputs: List[cp.ComponentOutput] = list(manager.outputs)
        for measuring_input in manager.inputs:
            if measuring_input.source_output is not None:
                all_outputs.append(measuring_input.source_output)
        for index, output in enumerate(all_outputs):
            output.global_index = index
        manager.i_prepare_simulation()

        rows = []
        for timestep, powers_in_watt in enumerate(steps):
            stsv = cp.SingleTimeStepValues(len(all_outputs))
            for name, output in sources.items():
                stsv.set_output_value(output, powers_in_watt[name])
            manager.i_simulate(timestep, stsv, force_convergence=False)
            rows.append(stsv.values)
        results = pd.DataFrame(rows)

        steps_per_kilowatt_hour = 1000.0 * 3600.0 / manager.my_simulation_parameters.seconds_per_timestep
        sums = {
            entry.name: cast(float, entry.value) * steps_per_kilowatt_hour
            for entry in manager.component_kpi_entries(all_outputs=all_outputs, postprocessing_results=results)
            if entry.unit == "kWh"
        }
        balance_in_watt = results.iloc[:, manager.total_electricity_to_or_from_grid.global_index]
        sums["import"] = float((-balance_in_watt).clip(lower=0.0).sum())
        return sums

    @pytest.mark.base
    def test_with_a_battery_the_loads_share_what_it_leaves_to_the_grid(self) -> None:
        """Catches battery electricity booked as grid electricity, and an import that no load's KPI holds.

        1. At night the battery gives 200 W of the 400 W: 150 W of the import are the air conditioner's, 50 W the heat
           pump's.
        2. The empty battery draws 16 W of standby beside the heat pump's 1,000 W, all from the grid.
        3. Solar power covers everything and 1,500 W are fed in.
        4. The battery charges with 700 W where 500 W are left over: 200 W of its own are from the grid.
        5. The battery covers all that solar power leaves over, 500 W.
        """
        steps = [
            {"pv": 0.0, "air_conditioner": 300.0, "heat_pump": 100.0, "battery": -200.0},
            {"pv": 0.0, "air_conditioner": 0.0, "heat_pump": 1000.0, "battery": 16.0},
            {"pv": 5000.0, "air_conditioner": 500.0, "heat_pump": 1000.0, "battery": 2000.0},
            {"pv": 1000.0, "air_conditioner": 0.0, "heat_pump": 500.0, "battery": 700.0},
            {"pv": 600.0, "air_conditioner": 300.0, "heat_pump": 800.0, "battery": -500.0},
        ]

        assert self.energies_in_watt_steps(steps, with_battery=True) == pytest.approx(
            {
                "Domestic hot water heat pump electricity from grid": 50.0 + 1000.0,
                "Battery electricity from grid": 16.0 + 200.0,
                "Other loads' electricity from grid": 150.0,
                "import": 200.0 + 1016.0 + 200.0,
            }
        )

    @pytest.mark.base
    def test_without_a_battery_each_load_takes_what_solar_power_leaves_over(self) -> None:
        """Catches the split changing a house without a battery.

        The air conditioner comes first: 200 W of solar power leave 100 W of its 300 W and all of the heat pump's
        100 W; 350 W leave it nothing and the heat pump 50 W.
        """
        steps = [
            {"pv": 200.0, "air_conditioner": 300.0, "heat_pump": 100.0},
            {"pv": 350.0, "air_conditioner": 300.0, "heat_pump": 100.0},
        ]

        assert self.energies_in_watt_steps(steps, with_battery=False) == pytest.approx(
            {
                "Domestic hot water heat pump electricity from grid": 150.0,
                "Other loads' electricity from grid": 100.0,
                "import": 250.0,
            }
        )

    @pytest.mark.base
    def test_the_solar_inverter_s_own_draw_is_an_other_load(self) -> None:
        """Catches the inverter's 2 W at dusk, published as negative production, left out of the sum or given to the heat pump."""
        sums = self.energies_in_watt_steps([{"pv": -2.0, "air_conditioner": 0.0, "heat_pump": 300.0}], with_battery=False)

        assert sums == pytest.approx(
            {"Domestic hot water heat pump electricity from grid": 300.0, "Other loads' electricity from grid": 2.0, "import": 302.0}
        )

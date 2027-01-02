"""The energy manager splits its import from the grid over the loads of the house and says in its KPIs what each takes."""

from typing import ClassVar, Dict, List, Mapping, Tuple, cast

import pandas as pd
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.controller_l2_energy_management_system.grid_shares import GridShares
from hisim.config import ComponentID
from hisim.contracts.kpi_structure import KpiEntry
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

    assert uncovered_in_watt.tolist() == pytest.approx([8000.0, 0.0, 11000.0, 0.0, 0.0])


@pytest.mark.base
def test_a_surplus_controller_leaves_uncovered_what_its_draw_exceeds_the_surplus_by() -> None:
    """Catches a district's draw counted that is not in the house's balance, or the part beyond the surplus left out.

    With a surplus of 300 W its draw of 1,000 W leaves 700 W; with 1,500 W of surplus nothing. Without a surplus the
    manager sends minus the draw and leaves it out of the balance.
    """
    uncovered_in_watt = GridShares.surplus_controller_uncovered_draw_in_watt(
        signal_in_watt=pd.Series([-700.0, 500.0, -1000.0]), draw_in_watt=pd.Series([1000.0, 1000.0, 1000.0])
    )

    assert uncovered_in_watt.tolist() == pytest.approx([700.0, 0.0, 0.0])


@pytest.mark.base
def test_the_draw_of_a_car_without_a_result_column_is_refused() -> None:
    """Catches the car's draw read from another output's column when its own is not among the results."""
    manager = rig._energy_manager()  # pylint: disable=protected-access
    offer_output = manager.add_component_output(
        source_output_name="DispatchTo_car_", source_tags=[lt.ComponentType.CAR_BATTERY, lt.InandOutputType.ELECTRICITY_TARGET],
        source_weight=5, source_load_type=lt.LoadTypes.ELECTRICITY, source_unit=lt.Units.WATT, output_description="The offer to the car.",
    )
    rig._wire_measured_participant(manager, "car", lt.ComponentType.CAR_BATTERY, 5)  # pylint: disable=protected-access

    with pytest.raises(ValueError, match="KPIs of car need its output"):
        manager.component_kpi_entries(
            all_outputs=[offer_output, manager.total_electricity_to_or_from_grid],
            postprocessing_results=pd.DataFrame({"offer": [3000.0], "balance": [-8000.0]}),
        )


@pytest.mark.base
def test_every_load_takes_the_same_part_of_its_uncovered_draw_from_the_grid() -> None:
    """Catches the battery's share left in the loads' grid electricity.

    With 300 W and 100 W uncovered, an import of 400 W (no battery) is theirs whole and one of 200 W half of it; a
    house without import takes nothing, nor does one in which nothing is uncovered. An import larger than the uncovered
    draws gives no load more than its draw.
    """
    part = GridShares.imported_part_of_uncovered_draws(
        grid_import_in_watt=pd.Series([400.0, 200.0, 0.0, 0.0, 900.0]),
        uncovered_draws_in_watt=[pd.Series([300.0, 300.0, 300.0, 0.0, 300.0]), pd.Series([100.0, 100.0, 100.0, 0.0, 100.0])],
    )

    assert part.tolist() == pytest.approx([1.0, 0.5, 0.0, 0.0, 1.0])


class TestSharesOfAHouse:
    """The KPIs of a manager that dispatched a few steps itself, in houses with different participants."""

    #: The participants the manager only measures, with the tag of their input.
    MEASURED: ClassVar[Mapping[str, lt.InandOutputType]] = {
        "pv": lt.InandOutputType.ELECTRICITY_PRODUCTION,
        "air_conditioner": lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED,
    }

    #: The participants the manager ranks, with their type and their weight, the lowest first.
    RANKED: ClassVar[Mapping[str, Tuple[lt.ComponentType, int]]] = {
        "district_controller": (lt.ComponentType.SURPLUS_CONTROLLER_DISTRICT, 1),
        "residents": (lt.ComponentType.RESIDENTS, 2),
        "chp": (lt.ComponentType.CHP, 3),
        "heat_pump": (lt.ComponentType.HEAT_PUMP_DHW, 4),
        "electrolyzer": (lt.ComponentType.ELECTROLYZER, 5),
        "fuel_cell": (lt.ComponentType.FUEL_CELL, 6),
        "car": (lt.ComponentType.CAR_BATTERY, 7),
        "battery": (lt.ComponentType.BATTERY, 8),
    }

    #: The name of the manager, whose own the KPI of the measured loads is.
    MANAGER: ClassVar[str] = "L2EMSElectricityController"

    @classmethod
    def kpis_and_import(cls, steps: List[Dict[str, float]]) -> Tuple[List[KpiEntry], float]:
        """Let a manager dispatch the steps and return its grid KPIs and its import from the grid in kWh.

        Args:
            steps: For each step the power of every participant in W, all steps with the same participants. They are
                those of ``MEASURED`` and ``RANKED`` and ``district``, the electricity a district passes to the house.

        Returns:
            The KPIs in kWh, and the manager's import.
        """
        manager = rig._energy_manager()  # pylint: disable=protected-access
        sources: Dict[str, cp.ComponentOutput] = {}
        for name in steps[0]:
            if name == "district":
                sources[name] = manager.electricity_to_building_from_district.source_output = cp.ComponentOutput(
                    name, "UnusedElectricity", lt.LoadTypes.ELECTRICITY, lt.Units.WATT, component_id=ComponentID(name)
                )
            elif name in cls.MEASURED:
                sources[name] = rig._wire_measured_signal(  # pylint: disable=protected-access
                    manager, name, "Power", [cls.MEASURED[name]]
                )
            else:
                component_type, weight = cls.RANKED[name]
                sources[name] = rig._wire_measured_participant(  # pylint: disable=protected-access
                    manager, name, component_type, weight
                )
                manager.add_component_output(
                    source_output_name=f"DispatchTo_{name}_",
                    source_tags=[component_type, lt.InandOutputType.ELECTRICITY_TARGET],
                    source_weight=weight,
                    source_load_type=lt.LoadTypes.ELECTRICITY,
                    source_unit=lt.Units.WATT,
                    output_description="The manager's signal to the participant.",
                )
        if "battery" in sources:
            for limit in (lt.InandOutputType.MAXIMUM_CHARGING_POWER, lt.InandOutputType.MINIMUM_CHARGING_POWER):
                sources[limit.name] = rig._wire_measured_signal(  # pylint: disable=protected-access
                    manager, "battery", limit.name, [lt.ComponentType.BATTERY, limit]
                )
        all_outputs = [*sources.values(), *manager.outputs]
        for index, output in enumerate(all_outputs):
            output.global_index = index
        manager.i_prepare_simulation()

        rows = []
        for timestep, powers_in_watt in enumerate(steps):
            stsv = cp.SingleTimeStepValues(len(all_outputs))
            for name, power_in_watt in powers_in_watt.items():
                stsv.set_output_value(sources[name], power_in_watt)
            manager.i_simulate(timestep, stsv, force_convergence=False)
            rows.append(stsv.values)
        results = pd.DataFrame(rows)

        entries = manager.component_kpi_entries(all_outputs=all_outputs, postprocessing_results=results)
        balance_in_watt = results.iloc[:, manager.total_electricity_to_or_from_grid.global_index]
        hours_per_step = manager.my_simulation_parameters.seconds_per_timestep / 3600.0
        return [entry for entry in entries if entry.unit == "kWh"], float((-balance_in_watt).clip(lower=0.0).sum()) * hours_per_step / 1000.0

    @classmethod
    def shares_in_watt_steps(cls, steps: List[Dict[str, float]]) -> Dict[str, float]:
        """Return the grid electricity by the component its KPI names and the import as "import", in W summed over the steps."""
        entries, import_in_kilowatt_hour = cls.kpis_and_import(steps)
        watt_steps_per_kilowatt_hour = 4000.0  # steps of 15 minutes
        shares = {cast(str, entry.name_of_source_component): cast(float, entry.value) for entry in entries}
        assert len(shares) == len(entries)
        return {name: value * watt_steps_per_kilowatt_hour for name, value in {**shares, "import": import_in_kilowatt_hour}.items()}

    @pytest.mark.base
    def test_each_load_has_a_kpi_of_its_own_and_a_producer_has_none(self) -> None:
        """Catches a load without a KPI, a CHP, fuel cell or district controller with one, and a KPI under another device's name.

        The electrolyzer has no KPI name of its own and takes that of the other loads, with itself as the source.
        """
        names = [*self.MEASURED, *self.RANKED]

        entries, _ = self.kpis_and_import([dict.fromkeys(names, 0.0)])

        assert sorted((entry.name_of_source_component, entry.name) for entry in entries) == sorted([
            ("residents", "Residents' electricity consumption from grid"),
            ("heat_pump", "Domestic hot water heat pump electricity from grid"),
            ("electrolyzer", "Other loads' electricity from grid"),
            ("car", "Electric car electricity consumption from grid"),
            ("battery", "Battery electricity from grid"),
            (self.MANAGER, "Other loads' electricity from grid"),
        ])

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

        assert self.shares_in_watt_steps(steps) == pytest.approx(
            {"heat_pump": 50.0 + 1000.0, "battery": 16.0 + 200.0, self.MANAGER: 150.0, "import": 200.0 + 1016.0 + 200.0}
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

        assert self.shares_in_watt_steps(steps) == pytest.approx({"heat_pump": 150.0, self.MANAGER: 100.0, "import": 250.0})

    @pytest.mark.base
    def test_a_measured_load_counts_without_solar_power_too(self) -> None:
        """Catches the air conditioner's KPI missing in a house without solar power: all of its 300 W are from the grid."""
        assert self.shares_in_watt_steps([{"air_conditioner": 300.0, "heat_pump": 100.0}]) == pytest.approx(
            {"heat_pump": 100.0, self.MANAGER: 300.0, "import": 400.0}
        )

    @pytest.mark.base
    def test_the_solar_inverter_s_own_draw_is_an_other_load(self) -> None:
        """Catches the inverter's 2 W at dusk, published as negative production, left out of the sum or given to the heat pump."""
        assert self.shares_in_watt_steps([{"pv": -2.0, "heat_pump": 300.0}]) == pytest.approx(
            {"heat_pump": 300.0, self.MANAGER: 2.0, "import": 302.0}
        )

    @pytest.mark.base
    def test_the_electricity_a_district_passes_on_covers_the_measured_loads_first(self) -> None:
        """Catches the district's electricity missing from what covers the measured loads.

        500 W from the district leave 300 W of the air conditioner's 800 W. The battery gives 200 W of the 400 W
        uncovered, so the air conditioner takes 150 W from the grid and the heat pump 50 W of its 100 W.
        """
        steps = [{"district": 500.0, "air_conditioner": 800.0, "heat_pump": 100.0, "battery": -200.0}]

        assert self.shares_in_watt_steps(steps) == pytest.approx(
            {"heat_pump": 50.0, "battery": 0.0, self.MANAGER: 150.0, "import": 200.0}
        )

    @pytest.mark.base
    def test_a_load_without_a_kpi_name_of_its_own_takes_its_share(self) -> None:
        """Catches the electrolyzer left out of the split: of 1,500 W imported it takes half, as the heat pump does."""
        steps = [{"heat_pump": 1000.0, "electrolyzer": 1000.0, "battery": -500.0}]

        assert self.shares_in_watt_steps(steps) == pytest.approx(
            {"heat_pump": 750.0, "electrolyzer": 750.0, "battery": 0.0, "import": 1500.0}
        )

    @pytest.mark.base
    def test_the_car_s_share_is_read_from_its_draw_beside_the_offer(self) -> None:
        """Catches the car's grid KPI computed from the offer alone.

        The car is offered 3,000 W and 0 W and draws 11,000 W both times, which leaves 8,000 W and 11,000 W to the
        grid. The negative part of the offer alone would book nothing.
        """
        steps = [{"pv": 3000.0, "car": 11000.0}, {"pv": 0.0, "car": 11000.0}]

        assert self.shares_in_watt_steps(steps) == pytest.approx({"car": 19000.0, self.MANAGER: 0.0, "import": 19000.0})

    @pytest.mark.base
    def test_a_chp_covers_the_deficit_of_all_loads_and_offers_the_rest_to_those_after_it(self) -> None:
        """Catches the CHP's electricity booked as grid electricity or given to one load alone.

        1. The CHP finds a deficit of 100 W and delivers 80 W. They count for the residents' 100 W before it and the heat
           pump's 300 W after it alike: of the 320 W imported 80 W are the residents', 240 W the heat pump's.
        2. It gives 300 W, 200 W more than the deficit. These cover half of the heat pump's 400 W, as solar power
           would. The import of 200 W is split over the 100 W and 200 W that are left.
        """
        steps = [
            {"residents": 100.0, "chp": 80.0, "heat_pump": 300.0},
            {"residents": 100.0, "chp": 300.0, "heat_pump": 400.0},
        ]

        assert self.shares_in_watt_steps(steps) == pytest.approx(
            {"residents": 80.0 + 200.0 / 3.0, "heat_pump": 240.0 + 400.0 / 3.0, "import": 320.0 + 200.0}
        )

    @pytest.mark.base
    def test_the_surplus_controller_of_a_district_takes_nothing_of_the_loads_import(self) -> None:
        """Catches the residents' grid electricity changed by a district's request.

        1. Without surplus the manager sends the district's controller minus its 1,000 W and leaves them out of its
           balance: the import of 1,000 W is the residents' alone.
        2. With 300 W of surplus it counts them, and 700 W of them are uncovered. Of the 1,200 W imported the residents
           take the 500 W they draw; the other 700 W are in no load's share.
        3. The battery gives 600 W of these 1,200 W. It covers both alike, so the residents take 250 W of the 600 W
           imported; the controller's 350 W are in no load's share.
        """
        steps = [
            {"pv": 0.0, "district_controller": 1000.0, "residents": 1000.0, "battery": 0.0},
            {"pv": 300.0, "district_controller": 1000.0, "residents": 500.0, "battery": 0.0},
            {"pv": 300.0, "district_controller": 1000.0, "residents": 500.0, "battery": -600.0},
        ]

        assert self.shares_in_watt_steps(steps) == pytest.approx(
            {"residents": 1000.0 + 500.0 + 250.0, "battery": 0.0, self.MANAGER: 0.0, "import": 1000.0 + 1200.0 + 600.0}
        )

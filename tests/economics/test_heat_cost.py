"""Which cash flows the levelized cost of heat (LCOH) counts, and with which share.

The shares come from the energies the components declare on their ports. The expected numbers are worked out by hand in
the comments: the evaluations use no interest, stated prices without a rise and no maintenance, so every sum can be redone.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Mapping, Optional, Sequence

import numpy as np
import pandas as pd
import pytest

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.port_energies import LoopTag, MeterEnergy, PeerKind, PortEnergies, PortEnergy
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics import bridge
from hisim.economics.calculators.heat_cost import HeatCostAttribution, HeatCostBasis, HeatCosts, StageHeatAttribution
from hisim.economics.carriers import EnergyCarrier, revenue_subject
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.exports import write_cash_flow_timeline
from hisim.economics.facts import BillingDeterminants
from hisim.economics.parameters import EconomicParameters, StatedEnergyPrice
from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode
from hisim.economics.results import EvaluationMatrix, LifecycleCostResult
from hisim.economics.serialization import read_cash_flow_timelines, read_inputs, result_from_json, write_inputs
from hisim.economics.staged import Stage, StagedEvaluator
from hisim.economics.staged_exchanges import ExchangedSubjects
from hisim.economics.staged_record import EconomicsStageRecord, StageCatalogue
from hisim.economics.timeline import CashFlowEntry, CashFlowTimeline, CostCategory, SubjectKind
from hisim.loadtypes import ComponentType, EnergyBalanceCarrier, EnergyRole, Units
from tests.economics.synthetic_stages import SyntheticPlan, baseline_stage, brownfield_perspective, envelope_stage, heat_pump_stage, write_database

pytestmark = pytest.mark.base

HEAT = EnergyBalanceCarrier.SPACE_HEATING_HEAT
POWER = EnergyBalanceCarrier.ELECTRICITY
GIVES = EnergyRole.PRODUCTION
TAKES = EnergyRole.CONSUMPTION


def _port(
    subject: str, role: EnergyRole, carrier: EnergyBalanceCarrier, energy_in_kwh: float, steps_in_kwh: Optional[Sequence[float]] = None, port: str = "port"
) -> PortEnergy:
    """One port of a component, with its energy per step when `steps_in_kwh` is given."""
    return PortEnergy(
        subject=subject,
        port=port,
        role=role,
        carrier=carrier,
        environment=None,
        peer="peer",
        peer_kind=PeerKind.METER,
        energy_of_simulated_period_in_kwh=energy_in_kwh,
        energy_per_step_in_kwh=None if steps_in_kwh is None else np.array(steps_in_kwh),
    )


def _boiler_house(*further: PortEnergy) -> PortEnergies:
    """A gas boiler that burns 12,000 kWh for 10,000 kWh of heat, and appliances with 3,000 kWh of electricity."""
    return PortEnergies(
        ports=(
            _port("Boiler", GIVES, HEAT, 10000.0),
            _port("Boiler", TAKES, EnergyBalanceCarrier.NATURAL_GAS, 12000.0),
            _port("Occupancy", TAKES, POWER, 3000.0),
            *further,
        )
    )


def _heat_pump_house(*further: PortEnergy) -> PortEnergies:
    """A heat pump that takes 4,000 kWh of electricity for 12,000 kWh of heat, and appliances with 2,000 kWh."""
    return PortEnergies(
        ports=(_port("HeatPump", GIVES, HEAT, 12000.0), _port("HeatPump", TAKES, POWER, 4000.0), _port("Occupancy", TAKES, POWER, 2000.0), *further)
    )


def _chp_house(heat_in_kwh: float, electricity_in_kwh: float) -> PortEnergies:
    """A combined heat and power unit (CHP) that burns 12,000 kWh of gas in one step, as the cost engine records it."""
    return HeatCostAttribution.with_heat_attribution(
        PortEnergies(
            ports=(
                _port("CHP", GIVES, HEAT, heat_in_kwh, [heat_in_kwh]),
                _port("CHP", GIVES, POWER, electricity_in_kwh, [electricity_in_kwh]),
                _port("CHP", TAKES, EnergyBalanceCarrier.NATURAL_GAS, 12000.0, [12000.0]),
            )
        )
    )


def _with_disagreeing_meter(port_energies: PortEnergies) -> PortEnergies:
    """The record with an electricity meter that read another amount than the ports declare."""
    return replace(port_energies, meters=(MeterEnergy("ElectricityMeter", POWER, "FromGrid", "ToGrid", 9000.0, 0.0, agrees=False),))


def _shares(port_energies: PortEnergies) -> StageHeatAttribution:
    """The heat shares of a house that has some."""
    attribution = HeatCostAttribution.of_stage(port_energies)
    assert attribution is not None
    return attribution


def _entry(year: int, amount_in_euro: float, category: CostCategory, subject: str, kind: SubjectKind = SubjectKind.COMPONENT) -> CashFlowEntry:
    """One cash flow with an exact amount."""
    return CashFlowEntry(year=year, amount_in_euro=UncertainValue.exact(amount_in_euro), category=category, subject=subject, subject_kind=kind)


class TestTheCarriers:
    """Every carrier the house can buy has a share, taken from the ports that consume it."""

    def test_every_bought_carrier_and_the_carrier_its_consumers_declare(self):
        """The whole table, written out: LPG is burned at a port that declares natural gas."""
        assert HeatCostAttribution.balance_carriers() == {
            EnergyCarrier.ELECTRICITY: EnergyBalanceCarrier.ELECTRICITY,
            EnergyCarrier.NATURAL_GAS: EnergyBalanceCarrier.NATURAL_GAS,
            EnergyCarrier.LPG: EnergyBalanceCarrier.NATURAL_GAS,
            EnergyCarrier.HEATING_OIL: EnergyBalanceCarrier.HEATING_OIL,
            EnergyCarrier.PELLETS: EnergyBalanceCarrier.PELLETS,
            EnergyCarrier.WOOD_CHIPS: EnergyBalanceCarrier.WOOD_CHIPS,
            EnergyCarrier.DISTRICT_HEATING: EnergyBalanceCarrier.DISTRICT_HEAT,
            EnergyCarrier.HYDROGEN: EnergyBalanceCarrier.HYDROGEN,
            EnergyCarrier.DIESEL: EnergyBalanceCarrier.DIESEL,
        }

    def test_no_priced_carrier_and_no_metered_carrier_is_missing(self):
        """A carrier added to either vocabulary without the other would leave its bill out of the cost of heat."""
        table = HeatCostAttribution.balance_carriers()
        assert set(EnergyCarrier) - set(table) == {EnergyCarrier.ELECTRICITY_FEED_IN}
        assert set(table.values()) == EnergyPort.METERED_CARRIERS

    @pytest.mark.parametrize("carrier", sorted(set(EnergyCarrier) - {EnergyCarrier.ELECTRICITY_FEED_IN}))
    def test_the_bill_of_a_generators_only_carrier_counts_in_full(self, carrier):
        """A house whose one consumer is a heat generator: its bill of 500 EUR is a heat cost, whatever it burns."""
        record = PortEnergies(ports=(_port("Generator", GIVES, HEAT, 900.0), _port("Generator", TAKES, HeatCostAttribution.balance_carriers()[carrier], 1000.0)))
        timeline = CashFlowTimeline(entries=[_entry(1, 500.0, CostCategory.ENERGY_WORKING, carrier.value, SubjectKind.CARRIER)])
        assert HeatCosts.npv(HeatCostBasis.for_single_stage(900.0, record).marked(timeline), 0.0).best_estimate == pytest.approx(500.0)

    def test_a_home_battery_consumes_its_losses_and_a_car_its_charge(self):
        """4,000 of 8,000 kWh: heat pump 4,000, appliances 2,000, car 1,900, battery 1,000 in and 900 out; PV consumes nothing."""
        record = _heat_pump_house(
            _port("PV", GIVES, POWER, 6000.0),
            _port("Car", TAKES, POWER, 1900.0),
            _port("Battery", TAKES, POWER, 1000.0, port="Charge"),
            _port("Battery", GIVES, POWER, 900.0, port="Discharge"),
        )
        assert _shares(record).carrier_shares["ELECTRICITY"] == pytest.approx(0.5)

    def test_a_fuel_shared_with_a_device_that_makes_no_heat_is_split(self):
        """A hydrogen boiler burns 4,000 kWh, a fuel cell that only makes electricity 6,000 kWh."""
        record = PortEnergies(
            ports=(
                _port("Boiler", GIVES, HEAT, 3600.0),
                _port("Boiler", TAKES, EnergyBalanceCarrier.HYDROGEN, 4000.0),
                _port("FuelCell", GIVES, POWER, 3000.0),
                _port("FuelCell", TAKES, EnergyBalanceCarrier.HYDROGEN, 6000.0),
            )
        )
        assert _shares(record).carrier_shares["HYDROGEN"] == pytest.approx(0.4)
        assert dict(_shares(record).subject_weights) == {"Boiler": 1.0}


class TestTheHeatSubjects:
    """Which components' own cash flows are heat costs."""

    def test_generators_storages_and_emitters_count_and_nothing_else(self):
        """Also a generator that never ran and a solar collector known only by its loop; not the building, PV or a cooler."""
        record = PortEnergies(
            ports=(
                _port("IdleHeatPump", GIVES, HEAT, 0.0),
                _port("Tank", EnergyRole.STORED_CHANGE, EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT, 5.0),
                _port("DistrictHeating", TAKES, EnergyBalanceCarrier.DISTRICT_HEAT, 9000.0),
                _port("SolarThermal", TAKES, POWER, 80.0),
                _port("ElectricHeater", GIVES, HEAT, 1000.0),
                _port("ElectricHeater", TAKES, POWER, 1000.0),
                _port("Building", TAKES, HEAT, 10000.0),
                _port("PV", GIVES, POWER, 5000.0),
                _port("Cooler", TAKES, EnergyBalanceCarrier.COOLING, 1500.0),
                _port("Cooler", TAKES, POWER, 500.0),
                _port("Occupancy", TAKES, POWER, 2420.0),
            ),
            loop_tags=(
                LoopTag("HeatDistribution", "rooms", HEAT, supplies=False),
                LoopTag("DistrictHeating", "rooms", HEAT, supplies=True),
                LoopTag("SolarThermal", "tank", EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT, supplies=True),
            ),
        )
        shares = _shares(record)
        assert dict(shares.subject_weights) == dict.fromkeys(["DistrictHeating", "ElectricHeater", "HeatDistribution", "IdleHeatPump", "SolarThermal", "Tank"], 1.0)
        assert shares.carrier_shares["DISTRICT_HEATING"] == 1.0
        # The collector's pump and the heater take 1,080 of 4,000 kWh.
        assert shares.carrier_shares["ELECTRICITY"] == pytest.approx(0.27)

    @pytest.mark.parametrize("share", [-0.1, 1.1, float("nan")])
    def test_a_share_outside_zero_to_one_is_refused(self, share):
        """No component and no carrier is a heat cost by less than nothing or more than wholly."""
        with pytest.raises(ValueError, match="between 0 and 1"):
            StageHeatAttribution({"HeatPump": share}, {})
        with pytest.raises(ValueError, match="between 0 and 1"):
            StageHeatAttribution({}, {"ELECTRICITY": share})


class TestDevicesWithTwoUsefulOutputs:
    """A CHP and a reversible heat pump count with the heat in their useful output."""

    #: Winter: 30 kWh of heat for 10 kWh. Summer: 30 kWh of cooling for 5 kWh. Standby: 2 kWh for nothing.
    AIR_CONDITIONER = PortEnergies(
        ports=(
            _port("AirConditioner", GIVES, HEAT, 30.0, [30.0, 0.0, 0.0]),
            _port("AirConditioner", TAKES, EnergyBalanceCarrier.COOLING, 30.0, [0.0, 30.0, 0.0]),
            _port("AirConditioner", TAKES, POWER, 17.0, [10.0, 5.0, 2.0]),
            _port("Occupancy", TAKES, POWER, 3.0, [1.0, 1.0, 1.0]),
        )
    )

    def test_the_electricity_of_a_reversible_unit_is_split_step_by_step(self):
        """All of the winter, none of the summer and half of the standby: 10 + 0 + 1 = 11 of the house's 20 kWh.

        Half the unit's output is heat, so half of its own cash flows count; half its electricity would be 8.5 kWh.
        """
        recorded = HeatCostAttribution.with_heat_attribution(self.AIR_CONDITIONER)
        assert [port.heat_energy_of_simulated_period_in_kwh for port in recorded.ports] == [None, None, pytest.approx(11.0), None]
        reloaded = PortEnergies.from_json(recorded.to_json())
        assert all(port.energy_per_step_in_kwh is None for port in reloaded.ports)
        for record in (recorded, reloaded):
            assert _shares(record).subject_weights["AirConditioner"] == pytest.approx(0.5)
            assert _shares(record).carrier_shares["ELECTRICITY"] == pytest.approx(11.0 / 20.0)

    def test_a_record_without_the_split_is_refused(self):
        """Without the energy per step nobody can know what went into the heat, so no share is guessed."""
        without_steps = PortEnergies.from_json(self.AIR_CONDITIONER.to_json())
        assert HeatCostAttribution.with_heat_attribution(without_steps) == without_steps
        with pytest.raises(CostDataError, match="AirConditioner has two useful outputs"):
            HeatCostAttribution.of_stage(without_steps)

    def test_a_chp_counts_with_its_heat(self):
        """7,000 kWh of heat beside 3,000 kWh of electricity: 0.7 of the unit and of its gas; it buys no electricity."""
        shares = _shares(_chp_house(7000.0, 3000.0))
        assert shares.subject_weights["CHP"] == pytest.approx(0.7)
        assert shares.carrier_shares["NATURAL_GAS"] == pytest.approx(0.7)
        assert shares.carrier_shares["ELECTRICITY"] == 0.0

    @pytest.mark.parametrize("heat_in_kwh, cooling_in_kwh, share", [(0.0, 2000.0, 0.0), (0.0, 0.0, 1.0), (2000.0, 0.0, 1.0), (500.0, 1500.0, 0.25)])
    def test_the_heat_in_the_useful_output(self, heat_in_kwh, cooling_in_kwh, share):
        """A unit that only cooled is no heat cost; one that never ran stands ready for the heating."""
        ports = (_port("Unit", GIVES, HEAT, heat_in_kwh), _port("Unit", TAKES, EnergyBalanceCarrier.COOLING, cooling_in_kwh))
        assert HeatCostAttribution.heat_share_of_useful_output(ports) == share

    def test_a_unit_that_only_cooled_is_no_heat_subject_of_the_evaluation(self):
        """Its price does not enter the cost of heat, so an unknown price must not withhold the figure."""
        cooled = (_port("Unit", GIVES, HEAT, 0.0), _port("Unit", TAKES, EnergyBalanceCarrier.COOLING, 900.0), _port("Unit", TAKES, POWER, 300.0))
        assert HeatCostBasis.for_single_stage(12000.0, _heat_pump_house(*cooled)).heat_subjects == {"HeatPump"}


class TestUnknownShares:
    """Shares nobody can know: no figure without a record, no cost run with a wrong one."""

    @pytest.mark.parametrize("record", [None, PortEnergies(ports=()), PortEnergies(ports=(_port("Occupancy", TAKES, POWER, 3000.0),))])
    def test_no_record_or_no_heat_gives_no_figure(self, record):
        """Inputs stored without port energies, and a house in which nothing makes heat."""
        assert HeatCostAttribution.of_stage(record) is None
        basis = HeatCostBasis.for_single_stage(10000.0, record)
        assert basis.stages is None and basis.heat_subjects == frozenset()
        marked = basis.marked(CashFlowTimeline(entries=[_entry(0, 100.0, CostCategory.INVESTMENT, "HeatPump")]))
        assert [entry.heat_cost_share for entry in marked.entries] == [None]

    def test_one_stage_without_a_record_leaves_the_plan_without_a_figure(self):
        """The heat costs of some years only are not the plan's heat costs."""
        assert HeatCostBasis.for_staged_plan(10000.0, [_boiler_house(), None], [0, 1]).stages is None

    def test_a_disagreeing_meter_is_an_unresolved_subject_of_the_cost_run(self):
        """The bridge names the meter, so the cost run fails instead of stating a wrong cost of heat."""
        record = _with_disagreeing_meter(_heat_pump_house())
        ((meter, reason),) = HeatCostAttribution.completeness_problems(record)
        assert meter == "ElectricityMeter" and "not declared" in reason
        start = datetime(2026, 1, 1)
        run = SimpleNamespace(year=2026, seconds_per_timestep=900, start_date=start, end_date=start + timedelta(days=365), economic_context=None)
        inputs = bridge.build_evaluation_inputs([], [], pd.DataFrame(), run, port_energies=record)
        assert [(item.subject, item.reason) for item in inputs.unresolved_subjects] == [(meter, reason)]
        assert not HeatCostAttribution.completeness_problems(_heat_pump_house())

    def test_the_bridge_records_what_went_into_the_heat_and_the_file_keeps_it(self, tmp_path):
        """The energy per step ends with the run, so the split has to be in the inputs the bridge writes."""
        start = datetime(2026, 1, 1)
        run = SimpleNamespace(year=2026, seconds_per_timestep=900, start_date=start, end_date=start + timedelta(days=365), economic_context=None)
        inputs = bridge.build_evaluation_inputs([], [], pd.DataFrame(), run, port_energies=TestDevicesWithTwoUsefulOutputs.AIR_CONDITIONER)
        write_inputs(inputs, str(tmp_path))
        reloaded = read_inputs(str(tmp_path)).port_energies
        assert reloaded is not None
        assert _shares(reloaded).carrier_shares["ELECTRICITY"] == pytest.approx(11.0 / 20.0)


class TestTheMarkedTimeline:
    """`HeatCostBasis.marked` gives every cash flow the share of the stage that booked it."""

    @staticmethod
    def _marked(basis: HeatCostBasis, entries: List[CashFlowEntry]) -> List[Optional[float]]:
        """The share of every entry."""
        return [entry.heat_cost_share for entry in basis.marked(CashFlowTimeline(entries=entries)).entries]

    def test_a_purchase_keeps_the_share_of_the_stage_that_bought_it(self):
        """Seven tenths of a CHP's output are heat in stage 0 and three tenths in stage 1, which enlarges it in year 5.

        By hand: 0.7 x 10,000 bought by stage 0, 0.7 x 300 maintained by stage 0 in year 5, 0.3 x 6,000 enlarged by
        stage 1 in year 5, 0.3 x 400 maintained by stage 1 in year 6, 0.7 x 1,200 and 0.3 x 1,000 of gas, less 0.3 x
        2,000 of the enlargement's value at the end = 7,000 + 210 + 1,800 + 120 + 840 + 300 - 600 = 9,670 EUR.
        """
        gas = SubjectKind.CARRIER
        booked = [
            (0, _entry(0, 10000.0, CostCategory.INVESTMENT, "CHP")),
            (0, _entry(5, 300.0, CostCategory.MAINTENANCE, "CHP")),
            (1, _entry(5, 6000.0, CostCategory.INVESTMENT, "CHP#increment_stage1")),
            (1, _entry(6, 400.0, CostCategory.MAINTENANCE, "CHP")),
            (0, _entry(5, 1200.0, CostCategory.ENERGY_WORKING, "NATURAL_GAS", gas)),
            (1, _entry(6, 1000.0, CostCategory.ENERGY_WORKING, "NATURAL_GAS", gas)),
            (1, _entry(10, -2000.0, CostCategory.RESIDUAL_VALUE, "CHP#increment_stage1")),
        ]
        basis = HeatCostBasis.for_staged_plan(
            10000.0, [_chp_house(7000.0, 3000.0), _chp_house(3000.0, 7000.0)], [stage for stage, _entry_ in booked], {"CHP#increment_stage1": "CHP"}
        )
        entries = [entry for _stage, entry in booked]
        assert self._marked(basis, entries) == pytest.approx([0.7, 0.7, 0.3, 0.3, 0.7, 0.3, 0.3])
        assert HeatCosts.npv(basis.marked(CashFlowTimeline(entries=entries)), 0.0).best_estimate == pytest.approx(9670.0)
        assert basis.heat_subjects == {"CHP", "CHP#increment_stage1"}

    def test_a_device_the_booking_stage_does_not_simulate_counts_as_in_the_stage_that_does(self):
        """Stage 1 removes the boiler and books the removal under the boiler's name, which only stage 0 knows."""
        basis = HeatCostBasis.for_staged_plan(10000.0, [_boiler_house(), _heat_pump_house()], [1])
        assert self._marked(basis, [_entry(4, 500.0, CostCategory.REMOVAL, "Boiler")]) == [1.0]

    def test_other_components_and_the_electricity_sold_do_not_count(self):
        """Windows, PV and the revenue; the revenue also when it is booked under the electricity bought."""
        basis = HeatCostBasis.for_single_stage(12000.0, _heat_pump_house())
        entries = [
            _entry(0, 9000.0, CostCategory.INVESTMENT, "Windows"),
            _entry(0, 8000.0, CostCategory.INVESTMENT, "PV"),
            _entry(1, -400.0, CostCategory.FEED_IN_REVENUE, "ELECTRICITY", SubjectKind.CARRIER),
            _entry(1, -400.0, CostCategory.FEED_IN_REVENUE, revenue_subject(EnergyCarrier.ELECTRICITY), SubjectKind.CARRIER),
            _entry(1, 900.0, CostCategory.ENERGY_WORKING, "ELECTRICITY", SubjectKind.CARRIER),
        ]
        assert self._marked(basis, entries) == pytest.approx([0.0, 0.0, 0.0, 0.0, 2.0 / 3.0])

    def test_a_carrier_without_a_share_is_refused(self):
        """A bill nobody knows the consumers of must not silently count as no heat cost."""
        with pytest.raises(ValueError, match="'COAL'"):
            HeatCostBasis.for_single_stage(1.0, _boiler_house()).marked(
                CashFlowTimeline(entries=[_entry(1, 1.0, CostCategory.ENERGY_WORKING, "COAL", SubjectKind.CARRIER)])
            )

    def test_a_timeline_the_stages_were_not_recorded_for_is_refused(self):
        """Two stages for one entry: some entry would be weighed with a foreign stage's share."""
        basis = HeatCostBasis.for_staged_plan(1.0, [_boiler_house(), _boiler_house()], [0, 1])
        with pytest.raises(ValueError):
            basis.marked(CashFlowTimeline(entries=[_entry(0, 1.0, CostCategory.INVESTMENT, "Boiler")]))

    def test_the_heat_costs_are_the_entries_times_their_shares_discounted(self):
        """16,000 EUR in year 0 and two thirds of 1,200 EUR in year 1, at 0 % and at 25 % interest."""
        timeline = HeatCostBasis.for_single_stage(12000.0, _heat_pump_house()).marked(
            CashFlowTimeline(
                entries=[
                    _entry(0, 16000.0, CostCategory.INVESTMENT, "HeatPump"),
                    _entry(0, 9000.0, CostCategory.INVESTMENT, "Windows"),
                    _entry(1, 1200.0, CostCategory.ENERGY_WORKING, "ELECTRICITY", SubjectKind.CARRIER),
                ]
            )
        )
        assert [entry.subject for entry in HeatCosts.entries(timeline)] == ["HeatPump", "ELECTRICITY"]
        assert HeatCosts.npv(timeline, 0.0).best_estimate == pytest.approx(16800.0)
        assert HeatCosts.npv(timeline, 0.25).best_estimate == pytest.approx(16640.0)


class TestTheLevelizedCostOfHeat:
    """The published figure of whole evaluations over ten years without interest, redone by hand.

    Every device costs what the test states, lasts twenty years and needs no maintenance, so half its price is left at
    the end. The figure is the sum of the heat costs over ten years of heat.
    """

    PRICES: Mapping[EnergyCarrier, StatedEnergyPrice] = {
        carrier: StatedEnergyPrice(UncertainValue.exact(working), UncertainValue.exact(standing))
        for carrier, working, standing in (
            (EnergyCarrier.ELECTRICITY, 0.30, 180.0),
            (EnergyCarrier.NATURAL_GAS, 0.10, 0.0),
            (EnergyCarrier.LPG, 0.12, 0.0),
        )
    }

    PERSPECTIVE = Perspective(id="new_house", installation_context=InstallationContext.GREENFIELD, subsidy_mode=SubsidyMode.none())

    #: What a gas boiler and a heat pump cost in these tests.
    BOILER = ("Boiler", ComponentType.GAS_HEATER, 9000.0)
    HEAT_PUMP = ("HeatPump", ComponentType.HEAT_PUMP, 16000.0)

    @pytest.fixture(name="database", scope="class")
    def fixture_database(self) -> CostDatabase:
        """The shipped database, for what the tests do not state."""
        return CostDatabase()

    @classmethod
    def _parameters(cls, *carriers: EnergyCarrier) -> EconomicParameters:
        """Ten years in Ireland, where LPG is sold, without interest, price rises, a carbon price or subsidies."""
        return EconomicParameters(
            observation_period_in_years=10,
            interest_rate=0.0,
            country="IE",
            price_basis_year=2026,
            co2_price_scenario="none",
            apply_subsidies=False,
            energy_prices={carrier: cls.PRICES[carrier] for carrier in carriers},
            general_price_escalation_rate=0.0,
            investment_price_escalation_rate=0.0,
            energy_price_escalation_rates=dict.fromkeys(carriers, 0.0),
        )

    @staticmethod
    def inputs(port_energies: Optional[PortEnergies], bought_in_kwh: Dict[EnergyCarrier, float], *devices, sold_in_kwh: float = 0.0) -> EvaluationInputs:
        """The inputs of a house with 10,000 kWh of heat a year; a device is its name, asset class and price in euro."""
        return EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[
                SubjectCostFacts(
                    name,
                    ComponentCostFacts(
                        asset_class=asset_class,
                        size=10.0,
                        size_unit=Units.KILOWATT,
                        investment_cost_override_in_euro=UncertainValue.exact(price_in_euro),
                        lifetime_override_in_years=20.0,
                        maintenance_rate_override=UncertainValue.exact(0.0),
                        fixed_operation_cost_override_in_euro_per_year=UncertainValue.exact(0.0),
                        override_source="test",
                    ),
                )
                for name, asset_class, price_in_euro in devices
            ],
            billing=[
                BillingDeterminants(
                    carrier=carrier, energy_bought_in_kwh=energy_in_kwh, energy_sold_in_kwh=sold_in_kwh if carrier is EnergyCarrier.ELECTRICITY else 0.0
                )
                for carrier, energy_in_kwh in bought_in_kwh.items()
            ],
            annual_heat_demand_in_kwh=10000.0,
            port_energies=port_energies,
        )

    def evaluate(self, database: CostDatabase, inputs: EvaluationInputs) -> LifecycleCostResult:
        """The evaluation under this class's assumptions, with the stated price of every carrier the house buys."""
        return EconomicEvaluator(database, self._parameters(*(item.carrier for item in inputs.billing))).evaluate(inputs, self.PERSPECTIVE)

    @staticmethod
    def _figures(result: LifecycleCostResult) -> List[float]:
        """The heat costs in euro and the levelized cost of heat in euro per kWh."""
        assert result.heat_cost_npv_in_euro is not None and result.levelized_cost_of_heat_in_euro_per_kwh is not None
        return [result.heat_cost_npv_in_euro.best_estimate, result.levelized_cost_of_heat_in_euro_per_kwh.best_estimate]

    @pytest.mark.parametrize("carrier, heat_costs_in_euro", [(EnergyCarrier.NATURAL_GAS, 16500.0), (EnergyCarrier.LPG, 18900.0)])
    def test_a_boiler_with_its_fuel(self, database, carrier, heat_costs_in_euro):
        """Boiler 9,000 - 4,500 left, plus ten years of 12,000 kWh at 0.10 EUR (gas) or 0.12 EUR (LPG)."""
        result = self.evaluate(database, self.inputs(_boiler_house(), {carrier: 12000.0, EnergyCarrier.ELECTRICITY: 3000.0}, self.BOILER))
        assert self._figures(result) == pytest.approx([heat_costs_in_euro, heat_costs_in_euro / 100000.0])
        assert set(result.heat_cost_subjects) == {"Boiler", carrier.value}

    def test_pv_a_car_and_more_appliances_leave_a_boilers_cost_of_heat_alone(self, database):
        """The whole house costs another amount, its heat still 0.165 EUR/kWh."""
        plain = self.evaluate(database, self.inputs(_boiler_house(), {EnergyCarrier.NATURAL_GAS: 12000.0, EnergyCarrier.ELECTRICITY: 3000.0}, self.BOILER))
        ports = _boiler_house(_port("Car", TAKES, POWER, 3000.0), _port("Dryer", TAKES, POWER, 1000.0), _port("PV", GIVES, POWER, 6000.0))
        bought = {EnergyCarrier.NATURAL_GAS: 12000.0, EnergyCarrier.ELECTRICITY: 5500.0}
        fuller = self.evaluate(database, self.inputs(ports, bought, self.BOILER, ("PV", ComponentType.PV, 14000.0), sold_in_kwh=4500.0))
        assert fuller.total_npv_in_euro.best_estimate > plain.total_npv_in_euro.best_estimate + 1000.0
        assert self._figures(fuller) == pytest.approx([16500.0, 0.165])

    def test_a_heat_pump_bears_its_share_of_the_electricity_and_of_the_standing_charge(self, database):
        """Heat pump 8,000 net; two thirds of ten years of 6,000 kWh at 0.30 EUR and of 180 EUR a year: 12,000 and 1,200."""
        result = self.evaluate(database, self.inputs(_heat_pump_house(), {EnergyCarrier.ELECTRICITY: 6000.0}, self.HEAT_PUMP))
        assert self._figures(result) == pytest.approx([21200.0, 0.212])

    def test_pv_lowers_the_cost_of_heat_of_a_heat_pump(self, database):
        """PV covers 2,400 of the 6,000 kWh: the bill for 3,600 kWh is 10,800 EUR, two thirds of it 7,200.

        The array itself and the revenue of the 3,600 kWh sold are no heat costs: 8,000 + 7,200 + 1,200 = 16,400 EUR.
        """
        ports = _heat_pump_house(_port("PV", GIVES, POWER, 6000.0))
        inputs = self.inputs(ports, {EnergyCarrier.ELECTRICITY: 3600.0}, self.HEAT_PUMP, ("PV", ComponentType.PV, 14000.0), sold_in_kwh=3600.0)
        result = self.evaluate(database, inputs)
        assert self._figures(result) == pytest.approx([16400.0, 0.164])
        assert set(result.heat_cost_subjects) == {"HeatPump", "ELECTRICITY"}

    def test_a_car_takes_over_a_part_of_the_standing_charge(self, database):
        """With 4,000 kWh for a car the heat pump has 4,000 of 10,000 kWh: 8,000 + 12,000 + 0.4 x 1,800 = 20,720 EUR."""
        ports = _heat_pump_house(_port("Car", TAKES, POWER, 4000.0))
        result = self.evaluate(database, self.inputs(ports, {EnergyCarrier.ELECTRICITY: 10000.0}, self.HEAT_PUMP))
        assert self._figures(result) == pytest.approx([20720.0, 0.2072])

    def test_without_heat_the_heat_costs_are_stated_and_the_figure_is_not(self, database):
        """Nothing to divide by."""
        inputs = replace(self.inputs(_heat_pump_house(), {EnergyCarrier.ELECTRICITY: 6000.0}, self.HEAT_PUMP), annual_heat_demand_in_kwh=None)
        result = self.evaluate(database, inputs)
        assert result.levelized_cost_of_heat_in_euro_per_kwh is None
        assert result.heat_cost_npv_in_euro is not None and result.heat_cost_npv_in_euro.best_estimate == pytest.approx(21200.0)

    def test_a_disagreeing_meter_fails_the_evaluation_and_the_staged_plan(self, database):
        """Also for stored inputs that never passed the bridge's check, in whichever stage the meter is."""
        good = self.inputs(_heat_pump_house(), {EnergyCarrier.ELECTRICITY: 6000.0}, self.HEAT_PUMP)
        bad = replace(good, port_energies=_with_disagreeing_meter(_heat_pump_house()))
        with pytest.raises(CostDataError, match="ElectricityMeter"):
            self.evaluate(database, bad)
        with pytest.raises(CostDataError, match="ElectricityMeter"):
            StagedEvaluator(database).evaluate([Stage(good, 0, "today"), Stage(bad, 4, "later")], self._parameters(EnergyCarrier.ELECTRICITY), self.PERSPECTIVE)

    def test_a_staged_exchange_counts_both_heaters_and_each_years_own_shares(self, database):
        """A gas boiler until year 4, then a heat pump under the same component name.

        Boiler 9,000 with 16 of 20 years written off with it: it is replaced, so nothing of it is left. Gas for four
        years: 4,800. Heat pump 16,000 in year 4, 14 of its 20 years left: - 11,200. Two thirds of six years of 6,000
        kWh and of the standing charge: 7,200 + 720. Together 9,000 + 4,800 + 16,000 - 11,200 + 7,920 = 26,520 EUR.
        """
        name = "heating-Generator"
        before = PortEnergies(ports=tuple(replace(port, subject=name) if port.subject == "Boiler" else port for port in _boiler_house().ports))
        after = PortEnergies(ports=tuple(replace(port, subject=name) if port.subject == "HeatPump" else port for port in _heat_pump_house().ports))
        stages = [
            Stage(self.inputs(before, {EnergyCarrier.NATURAL_GAS: 12000.0, EnergyCarrier.ELECTRICITY: 3000.0}, (name, *self.BOILER[1:])), 0, "gas"),
            Stage(self.inputs(after, {EnergyCarrier.ELECTRICITY: 6000.0}, (name, *self.HEAT_PUMP[1:])), 4, "heat pump"),
        ]
        record = EconomicsStageRecord((), {}, (), (), {}, {}, (), StageCatalogue((), (), {}), devices={})
        renamed = ExchangedSubjects.in_stages(stages, ExchangedSubjects.names_by_stage(stages, [record, record]))
        ports = renamed[1].inputs.port_energies
        assert ports is not None and {port.subject for port in ports.ports} == {f"{name}#exchange_stage1", "Occupancy"}
        parameters = self._parameters(EnergyCarrier.NATURAL_GAS, EnergyCarrier.ELECTRICITY)
        plan = StagedEvaluator(database).evaluate(renamed, parameters, self.PERSPECTIVE).plan
        assert plan.heat_subjects == {name, f"{name}#exchange_stage1"}
        assert self._figures(plan) == pytest.approx([26520.0, 0.2652])

    def test_an_enlarged_chp_counts_each_purchase_with_the_share_of_its_stage(self, database):
        """A CHP of 10 kW for 10,000 EUR gives seven tenths of its output as heat; in year 5 it grows to 16 kW, then three.

        Both stages burn 1,200 EUR of gas a year. Stage 0: 0.7 x (10,000 - 5,000 left + 5 x 1,200) = 7,700 EUR. Stage 1
        buys 6 of 16 kW for 6,000 EUR, of which 4,500 are left: 0.3 x (6,000 - 4,500 + 5 x 1,200) = 2,250 EUR.
        """
        before = self.inputs(_chp_house(7000.0, 3000.0), {EnergyCarrier.NATURAL_GAS: 12000.0}, ("CHP", ComponentType.CHP, 10000.0))
        after = self.inputs(_chp_house(3000.0, 7000.0), {EnergyCarrier.NATURAL_GAS: 12000.0}, ("CHP", ComponentType.CHP, 16000.0))
        after.cost_facts[0] = SubjectCostFacts("CHP", replace(after.cost_facts[0].facts, size=16.0))
        stages = [Stage(before, 0, "small"), Stage(after, 5, "large")]
        plan = StagedEvaluator(database).evaluate(stages, self._parameters(EnergyCarrier.NATURAL_GAS), self.PERSPECTIVE).plan
        assert set(plan.heat_cost_subjects) == {"CHP", "CHP#increment_stage1", "NATURAL_GAS"}
        assert self._figures(plan) == pytest.approx([9950.0, 0.0995])


class TestAPlanWithPriceRisesAndInterest:
    """The heat costs of the synthetic plan at 3 % interest over twelve years, in which everything rises by 2 % a year."""

    @staticmethod
    def _heat_cost_npv_in_euro(directory: Path, later_stage: Stage) -> float:
        """The heat costs of the synthetic house as it is, followed by `later_stage`."""
        parameters = EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON,
            interest_rate=SyntheticPlan.INTEREST_RATE,
            country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR,
            co2_price_scenario="none",
            apply_subsidies=False,
        )
        plan = StagedEvaluator(write_database(str(directory))).evaluate([baseline_stage(), later_stage], parameters, brownfield_perspective()).plan
        assert plan.heat_cost_npv_in_euro is not None
        return plan.heat_cost_npv_in_euro.best_estimate

    def test_a_boiler_followed_by_a_heat_pump(self, tmp_path):
        """The boiler is renewed for 6,000 EUR in year 1 and maintained for 120 EUR a year until year 4.

        Then a heat pump of 18,000 EUR is bought, maintained for 360 EUR a year; at the end it has 2 of its 10 years
        left. It takes three quarters of the 4,000 kWh the house buys for 0.30 EUR. The facade is no heat cost.
        """
        costs_in_euro = {year: 120.0 * 1.02 ** (year - 1) for year in range(1, 5)}
        costs_in_euro[1] += 6000.0 * 1.02
        costs_in_euro[4] += 18000.0 * 1.02**4
        costs_in_euro.update({year: (360.0 + 0.75 * 4000.0 * 0.30) * 1.02 ** (year - 1) for year in range(5, 13)})
        costs_in_euro[12] -= 0.2 * 18000.0 * 1.02**4
        by_hand_in_euro = sum(amount / 1.03**year for year, amount in costs_in_euro.items())
        assert by_hand_in_euro == pytest.approx(30077.17, abs=0.01)
        assert self._heat_cost_npv_in_euro(tmp_path, heat_pump_stage(4)) == pytest.approx(by_hand_in_euro, rel=1e-9)

    def test_a_boiler_kept_behind_an_insulated_facade(self, tmp_path):
        """The boiler is renewed in years 1 and 11 and has 9 of its 10 years left at the end.

        The insulation and the electricity, which no heater takes, are no heat costs.
        """
        costs_in_euro = {year: 120.0 * 1.02 ** (year - 1) for year in range(1, 13)}
        costs_in_euro[1] += 6000.0 * 1.02
        costs_in_euro[11] += 6000.0 * 1.02**11
        costs_in_euro[12] -= 0.9 * 6000.0 * 1.02**11
        by_hand_in_euro = sum(amount / 1.03**year for year, amount in costs_in_euro.items())
        assert by_hand_in_euro == pytest.approx(7947.74, abs=0.01)
        assert self._heat_cost_npv_in_euro(tmp_path, envelope_stage(0)) == pytest.approx(by_hand_in_euro, rel=1e-9)


class TestTheStoredResult:
    """What the files keep of the heat costs, and what a file from before them gives."""

    @pytest.fixture(name="result", scope="class")
    def fixture_result(self) -> LifecycleCostResult:
        """The heat-pump house of the class above."""
        evaluation = TestTheLevelizedCostOfHeat
        return evaluation().evaluate(
            CostDatabase(), evaluation.inputs(_heat_pump_house(), {EnergyCarrier.ELECTRICITY: 6000.0}, evaluation.HEAT_PUMP)
        )

    def test_a_stored_result_explains_the_same_figure(self, result, tmp_path):
        """The shares are a column of the cash-flow table, so the reloaded result lists the same heat costs."""
        write_cash_flow_timeline(EvaluationMatrix(results={result.perspective_id: result}), str(tmp_path))
        timeline = read_cash_flow_timelines(str(tmp_path))[result.perspective_id]
        reloaded = result_from_json(result.to_json(), timeline, result.ledger)
        assert reloaded.heat_cost_npv_in_euro == result.heat_cost_npv_in_euro
        assert reloaded.heat_subjects == result.heat_subjects == {"HeatPump"}
        assert reloaded.heat_cost_subjects == result.heat_cost_subjects
        figure = "levelized_cost_of_heat_in_euro_per_kwh"
        assert [entry.counted_share for entry in reloaded.explain(figure).entries] == [entry.counted_share for entry in result.explain(figure).entries]

    def test_an_older_file_loses_its_whole_household_figure(self, result):
        """It divided windows and appliances by the heat as well; under the same name it would be read as heat costs."""
        raw = result.to_json()
        for key in ("heat_cost_npv_in_euro", "heat_cost_subjects", "heat_subjects"):
            del raw[key]
        older = result_from_json(raw, result.timeline, result.ledger)
        assert older.levelized_cost_of_heat_in_euro_per_kwh is None and older.heat_cost_npv_in_euro is None
        assert older.total_npv_in_euro == result.total_npv_in_euro

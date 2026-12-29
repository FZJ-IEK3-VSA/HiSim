"""Unit tests for the port-derived household electricity balance (`hisim/economics/electricity_balance.py`).

Tests the household electricity chart nodes, consumer grouping (heat vs other), meter reconciliation,
euro annotations, residual node, battery round-trip loss, self-consumption and self-sufficiency on
hand-built `AnnualPortEnergies` records and timelines.
"""

import json
from dataclasses import replace
from typing import Dict, Optional

import pytest

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.port_energies import AnnualMeterEnergy, AnnualPortEnergies, AnnualPortEnergy, LoopTag
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics import views
from hisim.economics.calculators.aggregation import aggregate_timeline
from hisim.economics.calculators.heat_cost import HeatCostBasis
from hisim.economics.electricity_balance import EnergyBalanceFlows, EnergyBalanceNode, EnergyBalanceNodeKind, has_energy_balance
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope
from hisim.economics.results import AnnualEnergyQuantities, CashFlowTimeline, LifecycleCo2Result, LifecycleCostResult
from hisim.economics.staged import StagedEvaluator
from hisim.economics.timeline import Actor, CashFlowEntry, CostCategory, SubjectKind
from hisim.loadtypes import EnergyBalanceCarrier, EnergyRole
from tests.economics.synthetic_stages import SyntheticPlan, baseline_stage, brownfield_perspective, heat_pump_stage, write_database

pytestmark = pytest.mark.base


def _entry(
    year: int,
    amount: float,
    category: CostCategory,
    subject: str = "HeatPump",
    subject_kind: SubjectKind = SubjectKind.COMPONENT,
) -> CashFlowEntry:
    """Build one exact-amount timeline entry."""
    return CashFlowEntry(
        year=year,
        amount_in_euro=UncertainValue.exact(amount),
        category=category,
        subject=subject,
        subject_kind=subject_kind,
        payer=Actor.SYSTEM,
    )


def _make_result(
    entries,
    port_energies: Optional[AnnualPortEnergies] = None,
    quantities: Optional[Dict[str, AnnualEnergyQuantities]] = None,
) -> LifecycleCostResult:
    """Build a `LifecycleCostResult` with consistent timeline aggregates and optional annual port energies."""
    parameters = EconomicParameters(observation_period_in_years=20, interest_rate=0.03)
    timeline = CashFlowTimeline()
    timeline.extend(entries)
    aggregation = aggregate_timeline(
        timeline=timeline,
        actor_scope=ActorScope.SYSTEM,
        facts_by_subject={},
        co2_result=LifecycleCo2Result(),
        parameters=parameters,
        heat=HeatCostBasis(annual_heat_demand_in_kwh=None, stages=None),
    )
    return LifecycleCostResult(
        perspective_id="test",
        parameters=parameters,
        total_npv_in_euro=aggregation.total_npv_in_euro,
        equivalent_annual_cost_in_euro=aggregation.equivalent_annual_cost_in_euro,
        monthly_equivalent_cost_in_euro=aggregation.monthly_equivalent_cost_in_euro,
        npv_by_category=aggregation.npv_by_category,
        npv_by_component=aggregation.npv_by_component,
        npv_by_payer=aggregation.npv_by_payer,
        component_breakdowns=aggregation.component_breakdowns,
        annual_cost_series_nominal_in_euro=aggregation.annual_cost_series_nominal_in_euro,
        monthly_cost_year1_in_euro=aggregation.monthly_cost_year1_in_euro,
        heat_cost_npv_in_euro=aggregation.heat_cost_npv_in_euro,
        levelized_cost_of_heat_in_euro_per_kwh=aggregation.levelized_cost_of_heat_in_euro_per_kwh,
        heat_subjects=aggregation.heat_subjects,
        timeline=timeline,
        lifecycle_co2_result=LifecycleCo2Result(),
        scope_payer=aggregation.scope_payer,
        annual_port_energies=port_energies,
        annual_energy_quantities_by_carrier=quantities or {},
    )


def _elec_port(subject: str, role: EnergyRole, kwh: float, port_name: str = "Electricity") -> AnnualPortEnergy:
    """Build one electricity port."""
    return AnnualPortEnergy(subject=subject, port=port_name, role=role, carrier=EnergyBalanceCarrier.ELECTRICITY, energy_in_kwh_per_year=kwh)


def _elec_meter(bought: float, sold: float = 0.0) -> AnnualMeterEnergy:
    """Build the electricity meter's exchange."""
    return AnnualMeterEnergy(
        meter="ElectricityMeter", carrier=EnergyBalanceCarrier.ELECTRICITY, import_in_kwh_per_year=bought, export_in_kwh_per_year=sold
    )


def _flows(*ports: AnnualPortEnergy, bought: float = 0.0, sold: float = 0.0) -> EnergyBalanceFlows:
    """Build the balance of a house from its ports and what its meter bought and sold, billed as metered."""
    return views.energy_balance_flows(
        _make_result(
            [],
            port_energies=AnnualPortEnergies(ports=ports, meters=(_elec_meter(bought=bought, sold=sold),)),
            quantities={"ELECTRICITY": AnnualEnergyQuantities(bought_in_kwh=bought, sold_in_kwh=sold)},
        )
    )


class TestEnergyBalanceFlows:
    """V12: the port-derived electricity balance closes, groups heat/other consumers, and reconciles grid nodes."""

    def make_balanced_result(self) -> LifecycleCostResult:
        """A PV/battery/heat-pump house whose flows balance exactly, with a year-1 bill."""
        entries = [
            _entry(0, 20000.0, CostCategory.INVESTMENT),
            _entry(1, 1500.0, CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER),
            _entry(1, -600.0, CostCategory.FEED_IN_REVENUE, subject="ELECTRICITY_FEED_IN", subject_kind=SubjectKind.CARRIER),
        ]
        # sources 9000 + 3000 + 900 = 12900; sinks 3500 + 3400 + 5000 + 1000 = 12900.
        port_energies = AnnualPortEnergies(
            ports=(
                _elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0, "ElectricityOutput"),
                _elec_port("Battery", EnergyRole.CONSUMPTION, 1000.0, "ChargingPower"),
                _elec_port("Battery", EnergyRole.PRODUCTION, 900.0, "DischargingPower"),
                _elec_port("Battery", EnergyRole.STORED_CHANGE, 0.0, "StoredEnergy"),
                _elec_port("HeatPump", EnergyRole.CONSUMPTION, 3500.0, "ElectricalInputPowerSH"),
                AnnualPortEnergy("HeatPump", "ThermalPower", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 12000.0),
                _elec_port("Household", EnergyRole.CONSUMPTION, 3400.0, "ElectricalPowerConsumption"),
            ),
            meters=(_elec_meter(bought=3000.0, sold=5000.0),),
        )
        return _make_result(
            entries,
            port_energies=port_energies,
            quantities={"ELECTRICITY": AnnualEnergyQuantities(bought_in_kwh=3000.0, sold_in_kwh=5000.0)},
        )

    def test_flow_conservation_holds_at_every_node(self):
        """Both sides of the house's electricity carry the same energy; that is what makes it a balance."""
        flows = views.energy_balance_flows(self.make_balanced_result())
        assert sum(node.quantity_in_kwh for node in flows.sources) == pytest.approx(12900.0)
        assert sum(node.quantity_in_kwh for node in flows.sinks) == pytest.approx(12900.0)
        assert flows.house_electricity_total_in_kwh == pytest.approx(12900.0)

    def test_grid_nodes_equal_the_metered_quantities(self):
        """Import and export are the meter's own figures, or the euro annotation lies."""
        flows = views.energy_balance_flows(self.make_balanced_result())
        by_kind = {node.kind: node for node in flows.sources + flows.sinks}
        assert by_kind[EnergyBalanceNodeKind.GRID_IMPORT].quantity_in_kwh == pytest.approx(3000.0)
        assert by_kind[EnergyBalanceNodeKind.GRID_EXPORT].quantity_in_kwh == pytest.approx(5000.0)

    def test_euro_annotations_reconcile_with_the_year_one_bills(self):
        """Money only annotates the two grid nodes, and it is the bill, not a re-derivation."""
        result = self.make_balanced_result()
        flows = views.energy_balance_flows(result)
        bills = views.carrier_year_one_bills(result)
        by_kind = {node.kind: node for node in flows.sources + flows.sinks}
        assert by_kind[EnergyBalanceNodeKind.GRID_IMPORT].annotation_in_euro == pytest.approx(
            bills["ELECTRICITY"].total_excluding_feed_in_in_euro
        )
        assert by_kind[EnergyBalanceNodeKind.GRID_EXPORT].annotation_in_euro == pytest.approx(600.0)
        assert by_kind[EnergyBalanceNodeKind.GENERATOR].annotation_in_euro is None

    def test_grid_node_disagreeing_with_the_meter_raises(self):
        """A balance whose import is not the metered import would price the wrong quantity."""
        result = _make_result(
            [_entry(1, 1500.0, CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER)],
            port_energies=AnnualPortEnergies(
                ports=(
                    _elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0),
                    _elec_port("HeatPump", EnergyRole.CONSUMPTION, 9100.0),
                ),
                meters=(_elec_meter(bought=100.0),),
            ),
            quantities={"ELECTRICITY": AnnualEnergyQuantities(bought_in_kwh=5000.0)},
        )
        with pytest.raises(CostDataError, match="grid import"):
            views.energy_balance_flows(result)

    def test_imbalance_becomes_its_own_node_rather_than_disappearing(self):
        """A meter residual is real energy; it gets its own node rather than a quiet rounding."""
        result = _make_result(
            [_entry(1, 100.0, CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER)],
            port_energies=AnnualPortEnergies(
                ports=(
                    _elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0),
                    _elec_port("HeatPump", EnergyRole.CONSUMPTION, 4000.0),
                ),
            ),
            quantities={"ELECTRICITY": AnnualEnergyQuantities(bought_in_kwh=0.0)},
        )
        flows = views.energy_balance_flows(result)
        residual = [node for node in flows.sinks if node.kind is EnergyBalanceNodeKind.RESIDUAL]
        assert residual and residual[0].quantity_in_kwh == pytest.approx(5000.0)
        assert sum(node.quantity_in_kwh for node in flows.sinks) == pytest.approx(9000.0)

    def test_caption_shares_come_from_the_same_flows(self):
        """Self-consumption and autarky come from the port record, including battery net losses in net consumption."""
        flows = views.energy_balance_flows(self.make_balanced_result())
        # own generation = 9000, export = 5000 -> self-consumption = 4000 / 9000.
        assert flows.self_consumption_share == pytest.approx((9000.0 - 5000.0) / 9000.0)
        # net consumption = 3500 (HeatPump) + 3400 (Household) + 100 (Battery loss) = 7000; import = 3000.
        assert flows.self_sufficiency_share == pytest.approx((7000.0 - 3000.0) / 7000.0)
        assert flows.battery_round_trip_loss_in_kwh == pytest.approx(100.0)

    def test_ev_electric_heater_solar_pump_and_chp_are_grouped_and_included_in_shares(self):
        """Consumers left out by the old table enter the chart (grouped heat/other) and self-sufficiency."""
        port_energies = AnnualPortEnergies(
            ports=(
                # Two generators: PV + CHP (CHP is also a heat subject, but a net electricity producer).
                _elec_port("PVSouth", EnergyRole.PRODUCTION, 5000.0),
                _elec_port("SimpleCHP", EnergyRole.PRODUCTION, 2000.0),
                AnnualPortEnergy("SimpleCHP", "ThermalPower", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 6000.0),
                # Heat consumers: ElectricHeating (heat port) and SolarThermalSystem (heat loop tag).
                _elec_port("ElectricHeating", EnergyRole.CONSUMPTION, 1500.0),
                AnnualPortEnergy("ElectricHeating", "ThermalOutput", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 1500.0),
                _elec_port("SolarThermalSystem", EnergyRole.CONSUMPTION, 200.0),
                # Other consumers: Household + CarBattery (STORED_CHANGE ELECTRICITY + VEHICLE_ELECTRICITY discharge).
                _elec_port("Household", EnergyRole.CONSUMPTION, 3300.0),
                _elec_port("CarBattery", EnergyRole.CONSUMPTION, 2500.0),
                _elec_port("CarBattery", EnergyRole.STORED_CHANGE, 50.0, "StoredEnergy"),
                AnnualPortEnergy("CarBattery", "DrivePower", EnergyRole.PRODUCTION, EnergyBalanceCarrier.VEHICLE_ELECTRICITY, 2300.0),
            ),
            loop_tags=(LoopTag("SolarThermalSystem", "solar_dhw", EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT, True),),
            # Total consumption = 1500 + 200 + 3300 + 2500 = 7500; own generation = 7000 -> import 1500, export 1000.
            meters=(_elec_meter(bought=1500.0, sold=1000.0),),
        )
        result = _make_result(
            [_entry(1, 500.0, CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER)],
            port_energies=port_energies,
            quantities={"ELECTRICITY": AnnualEnergyQuantities(bought_in_kwh=1500.0, sold_in_kwh=1000.0)},
        )
        flows = views.energy_balance_flows(result)
        gen_subjects = [n.subject for n in flows.sources if n.kind is EnergyBalanceNodeKind.GENERATOR]
        assert gen_subjects == ["PVSouth", "SimpleCHP"]
        heat_subjects = [n.subject for n in flows.sinks if n.kind is EnergyBalanceNodeKind.HEAT_CONSUMER]
        other_subjects = [n.subject for n in flows.sinks if n.kind is EnergyBalanceNodeKind.OTHER_CONSUMER]
        assert heat_subjects == ["ElectricHeating", "SolarThermalSystem"]
        assert other_subjects == ["Household", "CarBattery"]
        sink_kinds = [n.kind for n in flows.sinks]
        assert sink_kinds == [
            EnergyBalanceNodeKind.HEAT_CONSUMER,
            EnergyBalanceNodeKind.HEAT_CONSUMER,
            EnergyBalanceNodeKind.OTHER_CONSUMER,
            EnergyBalanceNodeKind.OTHER_CONSUMER,
            EnergyBalanceNodeKind.GRID_EXPORT,
        ]
        assert flows.self_consumption_share == pytest.approx((7000.0 - 1000.0) / 7000.0)
        assert flows.self_sufficiency_share == pytest.approx((7500.0 - 1500.0) / 7500.0)
        assert flows.battery_round_trip_loss_in_kwh is None

    def test_meter_only_record_skips_instead_of_rendering(self):
        """Decision Q16: a content-free record is a skip, not a picture of a meter."""
        result = _make_result(
            [_entry(0, 20000.0, CostCategory.INVESTMENT)],
            port_energies=AnnualPortEnergies(meters=(_elec_meter(bought=2714.0, sold=17262.0),)),
        )
        assert not has_energy_balance(result)
        with pytest.raises(CostDataError, match="devices with electricity flows"):
            views.energy_balance_flows(result)

    def test_a_record_with_no_source_is_refused(self):
        """A balance fed by nothing is the meter-only stub arrived at from the other side."""
        result = _make_result(
            [_entry(1, 100.0, CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER)],
            port_energies=AnnualPortEnergies(
                ports=(
                    _elec_port("HeatPump", EnergyRole.CONSUMPTION, 4000.0),
                    _elec_port("Household", EnergyRole.CONSUMPTION, 3000.0),
                ),
            ),
        )
        assert not has_energy_balance(result)
        with pytest.raises(CostDataError, match="source"):
            views.energy_balance_flows(result)

    def test_a_record_with_no_sink_is_refused(self):
        """Generation with nowhere to go would draw a diagram that is all residual."""
        result = _make_result(
            [_entry(1, 100.0, CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER)],
            port_energies=AnnualPortEnergies(
                ports=(
                    _elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0),
                    _elec_port("Battery", EnergyRole.PRODUCTION, 500.0),
                    _elec_port("Battery", EnergyRole.STORED_CHANGE, -500.0, "StoredEnergy"),
                ),
            ),
        )
        assert not has_energy_balance(result)
        with pytest.raises(CostDataError, match="sink"):
            views.energy_balance_flows(result)

    def test_a_grid_node_without_a_meter_record_is_refused(self):
        """D25: an annotation nothing can be reconciled against is not drawn at all."""
        result = _make_result(
            [_entry(1, 100.0, CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER)],
            port_energies=AnnualPortEnergies(
                ports=(
                    _elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0),
                    _elec_port("HeatPump", EnergyRole.CONSUMPTION, 12000.0),
                ),
                meters=(_elec_meter(bought=3000.0),),
            ),
        )
        with pytest.raises(CostDataError, match="grid import"):
            views.energy_balance_flows(result)

    def test_an_off_grid_record_needs_no_meter_entry(self):
        """The other side of the same rule: with no grid node there is nothing to reconcile."""
        result = _make_result(
            [_entry(1, 100.0, CostCategory.MAINTENANCE)],
            port_energies=AnnualPortEnergies(
                ports=(
                    _elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0),
                    _elec_port("HeatPump", EnergyRole.CONSUMPTION, 9000.0),
                ),
            ),
        )
        flows = views.energy_balance_flows(result)
        assert flows.house_electricity_total_in_kwh == pytest.approx(9000.0)

    def test_a_battery_that_discharged_more_than_it_charged_reports_no_loss(self):
        """Carried-over charge is not energy the battery made: what it gave more came out of its store, without a loss."""
        result = _make_result(
            [_entry(1, 100.0, CostCategory.MAINTENANCE)],
            port_energies=AnnualPortEnergies(
                ports=(
                    _elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0),
                    _elec_port("Battery", EnergyRole.CONSUMPTION, 800.0, "ChargingPower"),
                    _elec_port("Battery", EnergyRole.PRODUCTION, 1000.0, "DischargingPower"),
                    _elec_port("Battery", EnergyRole.STORED_CHANGE, -200.0, "StoredEnergy"),
                    _elec_port("HeatPump", EnergyRole.CONSUMPTION, 9200.0),
                ),
            ),
        )
        assert views.energy_balance_flows(result).battery_round_trip_loss_in_kwh == 0.0

    def test_missing_port_energies_raises_a_located_error(self):
        """The skip predicate exists precisely so this error is never reached by a report."""
        result = _make_result([_entry(0, 20000.0, CostCategory.INVESTMENT)])
        assert not has_energy_balance(result)
        with pytest.raises(CostDataError, match="annual_port_energies"):
            views.energy_balance_flows(result)

    @pytest.mark.parametrize(("stored", "bought"), [(500.0, 700.0), (-500.0, 0.0)])
    def test_a_battery_that_ends_fuller_or_emptier_counts_its_losses_alone(self, stored, bought):
        """The rise of the stored energy is neither a loss nor used, and energy from before the run hides no loss."""
        flows = _flows(
            _elec_port("PVSystem", EnergyRole.PRODUCTION, 1000.0),
            _elec_port("Battery", EnergyRole.CONSUMPTION, 1000.0, "ChargingPower"),
            _elec_port("Battery", EnergyRole.PRODUCTION, 800.0 - stored, "DischargingPower"),
            _elec_port("Battery", EnergyRole.STORED_CHANGE, stored, "StoredEnergy"),
            _elec_port("Battery", EnergyRole.LOSS, 200.0, "HeatLoss"),
            _elec_port("Household", EnergyRole.CONSUMPTION, 1000.0),
            bought=bought, sold=0.0 if bought else 300.0,
        )
        assert flows.battery_round_trip_loss_in_kwh == pytest.approx(200.0)
        assert flows.self_sufficiency_share == pytest.approx((1200.0 - bought) / 1200.0)

    def test_a_battery_that_trades_with_the_grid_gives_shares_below_zero(self):
        """All the house generates is sold, and the battery buys 2,000 kWh and sells 1,800 kWh: no share is cut off at zero."""
        flows = _flows(
            _elec_port("PVSystem", EnergyRole.PRODUCTION, 5000.0),
            _elec_port("Battery", EnergyRole.CONSUMPTION, 2000.0),
            _elec_port("Battery", EnergyRole.PRODUCTION, 1800.0),
            _elec_port("Battery", EnergyRole.STORED_CHANGE, 0.0),
            bought=2000.0, sold=6800.0,
        )
        assert flows.self_consumption_share == pytest.approx(-0.36)
        assert flows.self_sufficiency_share == pytest.approx(-9.0)

    def test_a_loss_port_is_part_of_what_the_component_took(self):
        """The heat pump's standby loss is inside its consumption; a second count would raise the net consumption."""
        flows = _flows(
            _elec_port("PVSystem", EnergyRole.PRODUCTION, 1000.0),
            _elec_port("PVSystem", EnergyRole.LOSS, 50.0, "InverterLoss"),
            _elec_port("HeatPump", EnergyRole.CONSUMPTION, 4000.0),
            _elec_port("HeatPump", EnergyRole.LOSS, 100.0, "StartUpLoss"),
            bought=3000.0,
        )
        assert flows.house_electricity_total_in_kwh == pytest.approx(4000.0)
        assert flows.self_sufficiency_share == pytest.approx(0.25)

    @pytest.mark.parametrize(
        ("subject", "ran_as", "energy"),
        [("PVSystem", EnergyRole.PRODUCTION, -5.0), ("Transformer", EnergyRole.CONSUMPTION, 5.0)],
    )
    def test_a_port_that_ran_against_its_role_counts_on_the_other_side(self, subject, ran_as, energy):
        """A PV inverter whose standby draw exceeds its output takes electricity, as a consumer of the same amount does."""
        flows = _flows(_elec_port(subject, ran_as, energy), _elec_port("Household", EnergyRole.CONSUMPTION, 95.0), bought=100.0)
        assert {node.subject: node.quantity_in_kwh for node in flows.sinks} == {subject: 5.0, "Household": 95.0}
        assert flows.self_sufficiency_share == pytest.approx(0.0)

    def test_the_grid_nodes_read_the_electricity_meter_alone(self):
        """Gas that a gas meter counts is no electricity from the grid."""
        result = self.make_balanced_result()
        assert result.annual_port_energies is not None
        gas = AnnualMeterEnergy("GasMeter", EnergyBalanceCarrier.NATURAL_GAS, 12000.0, 0.0)
        with_gas = replace(result, annual_port_energies=replace(result.annual_port_energies, meters=result.annual_port_energies.meters + (gas,)))
        assert views.energy_balance_flows(with_gas) == views.energy_balance_flows(result)

    def test_an_unmetered_surplus_of_the_sinks_is_booked_as_a_source(self):
        """The residual stands on the side that lacks energy."""
        flows = _flows(
            _elec_port("PVSystem", EnergyRole.PRODUCTION, 1000.0), _elec_port("HeatPump", EnergyRole.CONSUMPTION, 4000.0), bought=1000.0
        )
        [residual] = [node for node in flows.sources if node.kind is EnergyBalanceNodeKind.RESIDUAL]
        assert residual.quantity_in_kwh == pytest.approx(2000.0)
        assert flows.house_electricity_total_in_kwh == pytest.approx(4000.0)

    def test_a_share_without_a_denominator_is_none(self):
        """A house that generates nothing has no self-consumption, one that uses nothing no self-sufficiency."""
        bought_only = _flows(
            _elec_port("HeatPump", EnergyRole.CONSUMPTION, 4000.0), _elec_port("Household", EnergyRole.CONSUMPTION, 1000.0), bought=5000.0
        )
        assert (bought_only.self_consumption_share, bought_only.self_sufficiency_share) == (None, 0.0)
        sold_only = _flows(_elec_port("PVEast", EnergyRole.PRODUCTION, 400.0), _elec_port("PVWest", EnergyRole.PRODUCTION, 600.0), sold=1000.0)
        assert (sold_only.self_consumption_share, sold_only.self_sufficiency_share) == (0.0, None)

    @pytest.mark.parametrize("subject", ["PVSystem", "Battery"])
    def test_one_device_beside_the_meter_is_no_balance(self, subject):
        """A battery that charges and discharges is one device, not two."""
        ports = [_elec_port(subject, EnergyRole.PRODUCTION, 900.0)]
        if subject == "Battery":
            ports += [_elec_port(subject, EnergyRole.CONSUMPTION, 1000.0), _elec_port(subject, EnergyRole.STORED_CHANGE, 0.0)]
        with pytest.raises(CostDataError, match="at least 2 devices"):
            _flows(*ports, bought=1000.0, sold=900.0)

    @pytest.mark.parametrize(("difference", "refused"), [(0.004, False), (0.006, True)])
    def test_the_grid_nodes_may_differ_from_the_bill_by_rounding(self, difference, refused):
        """The meter publishes the balance's column and the bill's separately; the error shows a difference this small."""
        result = replace(
            self.make_balanced_result(),
            annual_energy_quantities_by_carrier={"ELECTRICITY": AnnualEnergyQuantities(bought_in_kwh=3000.0 + difference, sold_in_kwh=5000.0)},
        )
        if refused:
            with pytest.raises(CostDataError, match="3,000.000 kWh but the meter bought 3,000.006 kWh"):
                views.energy_balance_flows(result)
        else:
            assert views.energy_balance_flows(result).self_sufficiency_share is not None


class TestTheRecordsRefuseWhatTheyCannotMean:
    """A record that contradicts itself is refused where it is made, not drawn."""

    @pytest.mark.parametrize(
        "fields",
        [
            {"kind": EnergyBalanceNodeKind.GENERATOR, "subject": None},
            {"kind": EnergyBalanceNodeKind.GRID_IMPORT, "subject": "PVSystem"},
            {"kind": EnergyBalanceNodeKind.HEAT_CONSUMER, "subject": "HeatPump", "annotation_in_euro": 12.0},
            {"kind": EnergyBalanceNodeKind.GENERATOR, "subject": "PVSystem", "quantity_in_kwh": -1.0},
            {"kind": EnergyBalanceNodeKind.GENERATOR, "subject": "PVSystem", "quantity_in_kwh": float("nan")},
        ],
    )
    def test_a_node_whose_fields_contradict_its_kind_is_refused(self, fields):
        """Only a device node names a component, only a grid node carries money, and no quantity is negative or NaN."""
        with pytest.raises(ValueError, match="contradict its kind"):
            EnergyBalanceNode(**{"label": "node", "quantity_in_kwh": 1.0, **fields})

    def test_a_port_without_a_finite_energy_is_refused(self):
        """NaN compares false with everything, so the component would vanish from the chart without a word."""
        with pytest.raises(ValueError, match="PVSystem.Electricity states nan"):
            _elec_port("PVSystem", EnergyRole.PRODUCTION, float("nan"))

    def test_the_record_reads_back_as_written(self):
        """`lifecycle_costs.json` keeps the ports, the loop tags and the meters, each energy per year."""
        record = AnnualPortEnergies(
            ports=(_elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0),),
            loop_tags=(LoopTag("Boiler", "space_heating", EnergyBalanceCarrier.SPACE_HEATING_HEAT, True),),
            meters=(_elec_meter(bought=3000.0, sold=5000.0),),
        )
        assert AnnualPortEnergies.from_json(json.loads(json.dumps(record.to_json()))) == record

    @pytest.mark.parametrize("energy", [-1.0, float("nan"), float("inf")])
    def test_a_meter_that_counts_no_quantity_is_refused(self, energy):
        """A meter counts each direction from zero upwards."""
        with pytest.raises(ValueError, match="an export of"):
            _elec_meter(bought=0.0, sold=energy)


def test_a_plan_shows_the_electricity_of_the_stage_active_in_year_one(tmp_path):
    """The heat pump of year 4 is not in the balance of year 1, whose bill the grid nodes carry."""
    parameters = EconomicParameters(
        observation_period_in_years=SyntheticPlan.HORIZON, interest_rate=SyntheticPlan.INTEREST_RATE, country=SyntheticPlan.COUNTRY,
        price_basis_year=SyntheticPlan.YEAR, co2_price_scenario="none", apply_subsidies=False,
    )
    evaluator = StagedEvaluator(write_database(tmp_path))
    subjects = {}
    for year in (0, 4):
        plan = evaluator.evaluate([baseline_stage(), heat_pump_stage(year)], parameters, brownfield_perspective()).plan
        assert plan.annual_port_energies is not None
        subjects[year] = {port.subject for port in plan.annual_port_energies.ports}
    assert SyntheticPlan.HEAT_PUMP_SUBJECT in subjects[0] and SyntheticPlan.BOILER_SUBJECT not in subjects[0]
    assert SyntheticPlan.BOILER_SUBJECT in subjects[4] and SyntheticPlan.HEAT_PUMP_SUBJECT not in subjects[4]

"""Unit tests for the port-derived household electricity balance (`hisim/economics/electricity_balance.py`).

Tests the household electricity chart nodes, consumer grouping (heat vs other), meter reconciliation,
euro annotations, residual node, battery round-trip loss, self-consumption and self-sufficiency on
hand-built `PortEnergies` records and timelines.
"""

from typing import Dict, Optional

import pytest

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.port_energies import LoopTag, MeterEnergy, PeerKind, PortEnergies, PortEnergy
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics import views
from hisim.economics.calculators.aggregation import aggregate_timeline
from hisim.economics.calculators.heat_cost import HeatCostBasis
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope
from hisim.economics.results import (
    AnnualEnergyQuantities,
    CashFlowTimeline,
    LifecycleCo2Result,
    LifecycleCostResult,
)
from hisim.economics.timeline import Actor, CashFlowEntry, CostCategory, SubjectKind
from hisim.loadtypes import EnergyBalanceCarrier, EnergyRole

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
    port_energies: Optional[PortEnergies] = None,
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
        heat=HeatCostBasis(annual_heat_demand_in_kwh=None, subject_weights_by_year=None, carrier_shares_by_year=None),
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
        heat_cost_subjects=aggregation.heat_cost_subjects,
        heat_subjects=aggregation.heat_subjects,
        timeline=timeline,
        lifecycle_co2_result=LifecycleCo2Result(),
        scope_payer=aggregation.scope_payer,
        annual_port_energies=port_energies,
        annual_energy_quantities_by_carrier=quantities or {},
    )


def _elec_port(
    subject: str,
    role: EnergyRole,
    kwh: float,
    port_name: str = "Electricity",
    peer: str = "ElectricityMeter",
    peer_kind: PeerKind = PeerKind.METER,
) -> PortEnergy:
    """Build one electricity `PortEnergy` entry."""
    return PortEnergy(
        subject=subject,
        port=port_name,
        role=role,
        carrier=EnergyBalanceCarrier.ELECTRICITY,
        environment=None,
        peer=peer,
        peer_kind=peer_kind,
        energy_of_simulated_period_in_kwh=kwh,
    )


def _elec_meter(bought: float, sold: float = 0.0, agrees: bool = True) -> MeterEnergy:
    """Build one electricity `MeterEnergy` entry."""
    return MeterEnergy(
        meter="ElectricityMeter",
        carrier=EnergyBalanceCarrier.ELECTRICITY,
        import_output="ElectricityFromGridInWatt",
        export_output="ElectricityToGridInWatt",
        import_of_simulated_period_in_kwh=bought,
        export_of_simulated_period_in_kwh=sold,
        agrees=agrees,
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
        port_energies = PortEnergies(
            ports=(
                _elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0, "ElectricityOutput"),
                _elec_port("Battery", EnergyRole.CONSUMPTION, 1000.0, "ChargingPower"),
                _elec_port("Battery", EnergyRole.PRODUCTION, 900.0, "DischargingPower"),
                _elec_port("Battery", EnergyRole.STORED_CHANGE, 0.0, "StoredEnergy", "Battery", PeerKind.STORE),
                _elec_port("HeatPump", EnergyRole.CONSUMPTION, 3500.0, "ElectricalInputPowerSH"),
                PortEnergy(
                    "HeatPump", "ThermalPower", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT,
                    None, "Building", PeerKind.COMPONENT, 12000.0,
                ),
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
        assert by_kind[views.EnergyBalanceNodeKind.GRID_IMPORT].quantity_in_kwh == pytest.approx(3000.0)
        assert by_kind[views.EnergyBalanceNodeKind.GRID_EXPORT].quantity_in_kwh == pytest.approx(5000.0)

    def test_euro_annotations_reconcile_with_the_year_one_bills(self):
        """Money only annotates the two grid nodes, and it is the bill, not a re-derivation."""
        result = self.make_balanced_result()
        flows = views.energy_balance_flows(result)
        bills = views.carrier_year_one_bills(result)
        by_kind = {node.kind: node for node in flows.sources + flows.sinks}
        assert by_kind[views.EnergyBalanceNodeKind.GRID_IMPORT].annotation_in_euro == pytest.approx(
            bills["ELECTRICITY"].total_excluding_feed_in_in_euro
        )
        assert by_kind[views.EnergyBalanceNodeKind.GRID_EXPORT].annotation_in_euro == pytest.approx(600.0)
        assert by_kind[views.EnergyBalanceNodeKind.GENERATOR].annotation_in_euro is None

    def test_grid_node_disagreeing_with_the_meter_raises(self):
        """A balance whose import is not the metered import would price the wrong quantity."""
        result = _make_result(
            [_entry(1, 1500.0, CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER)],
            port_energies=PortEnergies(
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
            port_energies=PortEnergies(
                ports=(
                    _elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0),
                    _elec_port("HeatPump", EnergyRole.CONSUMPTION, 4000.0),
                ),
            ),
            quantities={"ELECTRICITY": AnnualEnergyQuantities(bought_in_kwh=0.0)},
        )
        flows = views.energy_balance_flows(result)
        residual = [node for node in flows.sinks if node.kind is views.EnergyBalanceNodeKind.RESIDUAL]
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
        port_energies = PortEnergies(
            ports=(
                # Two generators: PV + CHP (CHP is also a heat subject, but a net electricity producer).
                _elec_port("PVSouth", EnergyRole.PRODUCTION, 5000.0),
                _elec_port("SimpleCHP", EnergyRole.PRODUCTION, 2000.0),
                PortEnergy(
                    "SimpleCHP", "ThermalPower", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT,
                    None, "Buffer", PeerKind.COMPONENT, 6000.0,
                ),
                # Heat consumers: ElectricHeating (heat port) and SolarThermalSystem (heat loop tag).
                _elec_port("ElectricHeating", EnergyRole.CONSUMPTION, 1500.0),
                PortEnergy(
                    "ElectricHeating", "ThermalOutput", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT,
                    None, "Building", PeerKind.COMPONENT, 1500.0,
                ),
                _elec_port("SolarThermalSystem", EnergyRole.CONSUMPTION, 200.0),
                # Other consumers: Household + CarBattery (STORED_CHANGE ELECTRICITY + VEHICLE_ELECTRICITY discharge).
                _elec_port("Household", EnergyRole.CONSUMPTION, 3300.0),
                _elec_port("CarBattery", EnergyRole.CONSUMPTION, 2500.0),
                _elec_port("CarBattery", EnergyRole.STORED_CHANGE, 50.0, "StoredEnergy", "CarBattery", PeerKind.STORE),
                PortEnergy(
                    "CarBattery", "DrivePower", EnergyRole.PRODUCTION, EnergyBalanceCarrier.VEHICLE_ELECTRICITY,
                    None, "Car", PeerKind.COMPONENT, 2300.0,
                ),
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
        gen_subjects = [n.subject for n in flows.sources if n.kind is views.EnergyBalanceNodeKind.GENERATOR]
        assert gen_subjects == ["PVSouth", "SimpleCHP"]
        heat_subjects = [n.subject for n in flows.sinks if n.kind is views.EnergyBalanceNodeKind.HEAT_CONSUMER]
        other_subjects = [n.subject for n in flows.sinks if n.kind is views.EnergyBalanceNodeKind.OTHER_CONSUMER]
        assert heat_subjects == ["ElectricHeating", "SolarThermalSystem"]
        assert other_subjects == ["Household", "CarBattery"]
        sink_kinds = [n.kind for n in flows.sinks]
        assert sink_kinds == [
            views.EnergyBalanceNodeKind.HEAT_CONSUMER,
            views.EnergyBalanceNodeKind.HEAT_CONSUMER,
            views.EnergyBalanceNodeKind.OTHER_CONSUMER,
            views.EnergyBalanceNodeKind.OTHER_CONSUMER,
            views.EnergyBalanceNodeKind.GRID_EXPORT,
        ]
        assert flows.self_consumption_share == pytest.approx((7000.0 - 1000.0) / 7000.0)
        assert flows.self_sufficiency_share == pytest.approx((7500.0 - 1500.0) / 7500.0)
        assert flows.battery_round_trip_loss_in_kwh is None

    def test_meter_only_record_skips_instead_of_rendering(self):
        """Decision Q16: a content-free record is a skip, not a picture of a meter."""
        result = _make_result(
            [_entry(0, 20000.0, CostCategory.INVESTMENT)],
            port_energies=PortEnergies(meters=(_elec_meter(bought=2714.0, sold=17262.0),)),
        )
        assert not views.has_energy_balance(result)
        with pytest.raises(CostDataError, match="device electricity flows"):
            views.energy_balance_flows(result)

    def test_a_record_with_no_source_is_refused(self):
        """A balance fed by nothing is the meter-only stub arrived at from the other side."""
        result = _make_result(
            [_entry(1, 100.0, CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER)],
            port_energies=PortEnergies(
                ports=(
                    _elec_port("HeatPump", EnergyRole.CONSUMPTION, 4000.0),
                    _elec_port("Household", EnergyRole.CONSUMPTION, 3000.0),
                ),
            ),
        )
        assert not views.has_energy_balance(result)
        with pytest.raises(CostDataError, match="source"):
            views.energy_balance_flows(result)

    def test_a_record_with_no_sink_is_refused(self):
        """Generation with nowhere to go would draw a diagram that is all residual."""
        result = _make_result(
            [_entry(1, 100.0, CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER)],
            port_energies=PortEnergies(
                ports=(
                    _elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0),
                    _elec_port("Battery", EnergyRole.PRODUCTION, 500.0),
                    _elec_port("Battery", EnergyRole.STORED_CHANGE, -500.0, "StoredEnergy", "Battery", PeerKind.STORE),
                ),
            ),
        )
        assert not views.has_energy_balance(result)
        with pytest.raises(CostDataError, match="sink"):
            views.energy_balance_flows(result)

    def test_a_grid_node_without_a_meter_record_is_refused(self):
        """D25: an annotation nothing can be reconciled against is not drawn at all."""
        result = _make_result(
            [_entry(1, 100.0, CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER)],
            port_energies=PortEnergies(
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
            port_energies=PortEnergies(
                ports=(
                    _elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0),
                    _elec_port("HeatPump", EnergyRole.CONSUMPTION, 9000.0),
                ),
            ),
        )
        flows = views.energy_balance_flows(result)
        assert flows.house_electricity_total_in_kwh == pytest.approx(9000.0)

    def test_a_battery_that_discharged_more_than_it_charged_reports_no_loss(self):
        """Carried-over charge is not energy the battery made, so the loss clamps at zero."""
        result = _make_result(
            [_entry(1, 100.0, CostCategory.MAINTENANCE)],
            port_energies=PortEnergies(
                ports=(
                    _elec_port("PVSystem", EnergyRole.PRODUCTION, 9000.0),
                    _elec_port("Battery", EnergyRole.CONSUMPTION, 800.0, "ChargingPower"),
                    _elec_port("Battery", EnergyRole.PRODUCTION, 1000.0, "DischargingPower"),
                    _elec_port("Battery", EnergyRole.STORED_CHANGE, -200.0, "StoredEnergy", "Battery", PeerKind.STORE),
                    _elec_port("HeatPump", EnergyRole.CONSUMPTION, 9200.0),
                ),
            ),
        )
        assert views.energy_balance_flows(result).battery_round_trip_loss_in_kwh == 0.0

    def test_missing_port_energies_raises_a_located_error(self):
        """The skip predicate exists precisely so this error is never reached by a report."""
        result = _make_result([_entry(0, 20000.0, CostCategory.INVESTMENT)])
        assert not views.has_energy_balance(result)
        with pytest.raises(CostDataError, match="annual_port_energies"):
            views.energy_balance_flows(result)

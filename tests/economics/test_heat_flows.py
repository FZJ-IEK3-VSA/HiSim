"""Delivered heat and heat subjects, read as queries over the port record (hisim-economics-ports-25a0.2).

The levelized cost of heat divides by the heat the house received: the space heat entering the rooms' heating
inputs plus the hot water drawn at the taps. These synthetic records make each case hand-checkable: one building,
the taps, several buildings, heat moving between two heat subjects, and an emitter whose declared ports book no heat
and that is a heat subject through its loop tag alone.
"""

from typing import Optional

import pytest

from hisim import loadtypes as lt
from hisim.contracts.port_energies import LoopTag, PeerKind, PortEnergies, PortEnergy
from hisim.economics import heat_flows

pytestmark = pytest.mark.base

CONSUMPTION = lt.EnergyRole.CONSUMPTION
PRODUCTION = lt.EnergyRole.PRODUCTION
STORED_CHANGE = lt.EnergyRole.STORED_CHANGE
SH = lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT
DHW = lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT
ELECTRICITY = lt.EnergyBalanceCarrier.ELECTRICITY
ROOMS = SH.name
TAPS = DHW.name


def port(
    subject: str,
    name: str,
    role: lt.EnergyRole,
    carrier: lt.EnergyBalanceCarrier,
    energy_of_simulated_period_in_kwh: float,
    peer: str = "boundary",
    peer_kind: PeerKind = PeerKind.BOUNDARY,
    environment: Optional[lt.EnvironmentNode] = None,
) -> PortEnergy:
    """One port of a synthetic record, its total in kWh."""
    return PortEnergy(
        subject,
        name,
        role,
        carrier,
        environment,
        peer,
        peer_kind,
        energy_of_simulated_period_in_kwh,
    )


def building_port(component_name: str, energy_of_simulated_period_in_kwh: float) -> PortEnergy:
    """A building's space-heating input, which is no heat subject itself."""
    return port(
        component_name,
        "HeatReceivedInWatt",
        CONSUMPTION,
        SH,
        energy_of_simulated_period_in_kwh,
        peer="Emitter",
        peer_kind=PeerKind.COMPONENT,
    )


def tank_tap_port(component_name: str, energy_of_simulated_period_in_kwh: float) -> PortEnergy:
    """The hot water a storage delivers to the taps, paired with the stored-change port that makes it a subject."""
    return port(
        component_name,
        "ThermalPowerConsumptionDHW",
        PRODUCTION,
        DHW,
        energy_of_simulated_period_in_kwh,
        peer=lt.EnvironmentNode.HOT_WATER_USE.value,
        environment=lt.EnvironmentNode.HOT_WATER_USE,
    )


def stored_heat_port(subject: str, carrier: lt.EnergyBalanceCarrier, energy_of_simulated_period_in_kwh: float) -> PortEnergy:
    """The storage-change port that makes a component a heat subject even when it runs on the boundary."""
    return port(
        subject,
        "Stored",
        STORED_CHANGE,
        carrier,
        energy_of_simulated_period_in_kwh,
        peer=subject,
        peer_kind=PeerKind.STORE,
    )


class TestDeliveredHeat:
    """The denominator of the levelized cost of heat is the heat the house received."""

    def test_a_building_receives_its_delivered_space_heat(self) -> None:
        """Catches reading an ideal demand or a generator's output instead of the building input's port total."""
        record = PortEnergies(
            ports=(
                building_port("Building", 3100.0),
                port("Boiler", "HeatDelivered", PRODUCTION, SH, 3250.0, peer="Building", peer_kind=PeerKind.COMPONENT),
            )
        )

        assert heat_flows.heat_subjects(record) == frozenset({"Boiler"})
        assert heat_flows.delivered_room_heat_in_kwh(record) == pytest.approx(3100.0, rel=1e-12)
        assert heat_flows.delivered_heat_by_carrier_in_kwh(record) == {ROOMS: pytest.approx(3100.0)}

    def test_the_taps_add_the_hot_water_a_heat_subject_delivers(self) -> None:
        """Catches leaving hot water out, and counting the tank's stored change as a second delivery."""
        record = PortEnergies(
            ports=(
                building_port("Building", 3100.0),
                stored_heat_port("DHWStorage", DHW, 5.0),
                tank_tap_port("DHWStorage", 900.0),
            )
        )

        assert heat_flows.heat_subjects(record) == frozenset({"DHWStorage"})
        assert heat_flows.delivered_room_heat_in_kwh(record) == pytest.approx(3100.0, rel=1e-12)
        assert heat_flows.delivered_hot_water_in_kwh(record) == pytest.approx(900.0, rel=1e-12)
        assert heat_flows.delivered_heat_by_carrier_in_kwh(record) == {
            ROOMS: pytest.approx(3100.0),
            TAPS: pytest.approx(900.0),
        }
        assert heat_flows.delivered_heat_in_kwh(record) == pytest.approx(4000.0, rel=1e-12)

    def test_several_buildings_are_summed(self) -> None:
        """Catches a query that keeps one port per peer or takes only the first building."""
        record = PortEnergies(
            ports=(
                building_port("BuildingA", 1200.0),
                building_port("BuildingB", 800.0),
                port("EmitterA", "HeatDelivered", PRODUCTION, SH, 1200.0, peer="BuildingA", peer_kind=PeerKind.COMPONENT),
                port("EmitterB", "HeatDelivered", PRODUCTION, SH, 800.0, peer="BuildingB", peer_kind=PeerKind.COMPONENT),
            )
        )

        assert heat_flows.heat_subjects(record) == frozenset({"EmitterA", "EmitterB"})
        assert heat_flows.delivered_room_heat_in_kwh(record) == pytest.approx(2000.0, rel=1e-12)

    def test_an_emitter_with_no_booked_heat_port_is_a_heat_subject_through_its_loop_tag(self) -> None:
        """Catches a subject rule that reads only booked ports and misses a tagging emitter with no heat port."""
        record = PortEnergies(
            ports=(building_port("Building", 1500.0),),
            loop_tags=(LoopTag("Emitter", "space_heating", SH, supplies=False),),
        )

        assert heat_flows.heat_subjects(record) == frozenset({"Emitter"})
        assert heat_flows.delivered_room_heat_in_kwh(record) == pytest.approx(1500.0, rel=1e-12)

    def test_heat_between_heat_subjects_is_not_delivered_heat(self) -> None:
        """Catches counting a boiler-to-tank or tank-to-taps port as a second delivery when its peer is a subject."""
        record = PortEnergies(
            ports=(
                port("Boiler", "HeatToTank", PRODUCTION, SH, 3300.0, peer="Buffer", peer_kind=PeerKind.COMPONENT),
                stored_heat_port("Buffer", SH, 0.0),
                port("Buffer", "HeatToRooms", CONSUMPTION, SH, 3300.0, peer="Building", peer_kind=PeerKind.COMPONENT),
                building_port("Building", 3200.0),
                port("Boiler", "HotWaterToTank", PRODUCTION, DHW, 950.0, peer="DHWTank", peer_kind=PeerKind.COMPONENT),
                stored_heat_port("DHWTank", DHW, 0.0),
                tank_tap_port("DHWTank", 900.0),
            )
        )

        # The buffer consumes space heat and stores it, so it is a heat subject; only the
        # building's input is delivered room heat. Hot water delivered to a heat-subject tank is
        # not tap draw; only the tank's delivery to the taps is.
        assert heat_flows.heat_subjects(record) == frozenset({"Boiler", "Buffer", "DHWTank"})
        assert heat_flows.delivered_room_heat_in_kwh(record) == pytest.approx(3200.0, rel=1e-12)
        assert heat_flows.delivered_hot_water_in_kwh(record) == pytest.approx(900.0, rel=1e-12)

    def test_a_room_heat_or_electricity_port_is_not_useful_heat(self) -> None:
        """Catches counting internal gains or electricity as delivered heat."""
        record = PortEnergies(
            ports=(
                building_port("Building", 1000.0),
                port("Building", "InternalGains", PRODUCTION, lt.EnergyBalanceCarrier.ROOM_HEAT, 500.0),
                port("Meter", "FromGrid", CONSUMPTION, ELECTRICITY, 2500.0, peer="Meter", peer_kind=PeerKind.METER),
            )
        )

        assert heat_flows.delivered_heat_by_carrier_in_kwh(record) == {ROOMS: pytest.approx(1000.0)}

    def test_an_empty_record_delivers_no_heat(self) -> None:
        """Catches a denominator invented from a missing record."""
        assert heat_flows.heat_subjects(PortEnergies()) == frozenset()
        assert not heat_flows.delivered_heat_by_carrier_in_kwh(PortEnergies())
        assert heat_flows.delivered_room_heat_in_kwh(PortEnergies()) == 0.0
        assert heat_flows.delivered_hot_water_in_kwh(PortEnergies()) == 0.0
        assert heat_flows.delivered_heat_in_kwh(PortEnergies()) == 0.0

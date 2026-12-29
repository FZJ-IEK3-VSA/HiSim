"""The port energies the energy balance hands to the cost engine: their content, their file spelling and their way in.

The record (:class:`~hisim.contracts.port_energies.PortEnergies`) is built from the balance of a synthetic run whose
numbers can be read off the test: a heat pump and a PV system whose electricity one meter reads, three 900 s steps
(``tests/test_energy_balance.py``, ``house``). The heat pump takes 1.0, 0.2 and 0.0 kWh of electricity and 3.0, 0.6 and
0.0 kWh of ambient heat and gives 4.0, 0.8 and 0.0 kWh of space heat; the PV system turns 0.4, 0.5 and 0.3 kWh of sun
into as much electricity; the meter publishes 0.6 kWh imported and 0.6 kWh exported.
"""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple
from unittest import mock

import numpy as np
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.contracts.energy_ports import EnergyPort, LoopQuantity
from hisim.contracts.port_energies import LoopTag, MeterEnergy, PeerKind, PortEnergies, PortEnergy
from hisim.energy_port import FluidLoop, LoopFluid
from hisim.postprocessing.energy_balance import ports as balance_ports
from hisim.simulationparameters import SimulationParameters
from tests.test_energy_balance import Column, Meter, house, report, wired_input

pytestmark = pytest.mark.base

CONSUMPTION, PRODUCTION = lt.EnergyRole.CONSUMPTION, lt.EnergyRole.PRODUCTION
ELECTRICITY = lt.EnergyBalanceCarrier.ELECTRICITY
SPACE_HEATING = lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT


def ports_by_name(record: PortEnergies) -> Dict[str, PortEnergy]:
    """The record's ports by ``subject.port``."""
    return {f"{port.subject}.{port.port}": port for port in record.ports}


class TaggingEmitter(cp.PhysicsComponent):
    """A stand-in emitter that tags its space-heating loop but books none of it in the energy balance."""

    LOOP = FluidLoop("space_heating", carrier=SPACE_HEATING, fluid=LoopFluid.WATER, supplies=True, may_cool=False, pumps=True)

    def port_sets(self) -> Tuple[cp.FluidLoopPortSet, ...]:
        """The one loop it tags, connected to nothing."""
        channels: Dict[LoopQuantity, Any] = {quantity: SimpleNamespace(field_name=quantity.value) for quantity in LoopQuantity}
        return (cp.FluidLoopPortSet(self.component_name, self.LOOP, channels),)

    def port_sets_in_the_energy_balance(self) -> Tuple[cp.FluidLoopPortSet, ...]:
        """None of them: the balance books no heat on its loop."""
        return ()


class TestTheRecordOfARun:
    """``EnergyBalanceReport.port_energies`` lists what the balance computed, and nothing it did not."""

    def test_every_declared_port_carries_its_total_its_steps_and_its_peer(self) -> None:
        """Catches a port that is dropped, summed with the wrong sign, or handed on without its peer.

        The heat pump's electricity is 1.0 + 0.2 + 0.0 = 1.2 kWh from the meter; its heat, 4.8 kWh, leaves to the
        boundary node it names; the PV system's 1.2 kWh of electricity go to the meter.
        """
        record = house(through_the_manager=False).port_energies()

        by_name = ports_by_name(record)
        assert set(by_name) == {"HeatPump.ElectricityIn", "HeatPump.AmbientIn", "HeatPump.HeatOut", "PV.SunIn", "PV.ElectricityOut"}
        electricity = by_name["HeatPump.ElectricityIn"]
        assert (electricity.role, electricity.carrier, electricity.environment) == (CONSUMPTION, ELECTRICITY, None)
        assert (electricity.peer, electricity.peer_kind) == ("Meter", PeerKind.METER)
        assert electricity.energy_of_simulated_period_in_kwh == pytest.approx(1.2)
        assert electricity.energy_per_step_in_kwh is not None
        np.testing.assert_allclose(electricity.energy_per_step_in_kwh, [1.0, 0.2, 0.0])
        heat = by_name["HeatPump.HeatOut"]
        assert (heat.role, heat.carrier, heat.environment) == (PRODUCTION, SPACE_HEATING, lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS)
        assert heat.peer_kind == PeerKind.BOUNDARY
        assert heat.energy_of_simulated_period_in_kwh == pytest.approx(4.8)
        pv = by_name["PV.ElectricityOut"]
        assert (pv.role, pv.peer, pv.energy_of_simulated_period_in_kwh) == (PRODUCTION, "Meter", pytest.approx(1.2))

    def test_the_meter_entry_is_what_the_meter_published_and_whether_it_agrees(self) -> None:
        """Catches a meter entry that reports what the ports moved instead of what the meter published.

        The meter publishes 2,800 W in the first 900 s step, 0.7 kWh, though its devices take only 0.6 kWh net: it
        does not agree, and the record says so with the published 0.7 kWh.
        """
        agreeing = house(through_the_manager=False).port_energies()
        disagreeing = house(metered_import_watt=(2800.0, 0.0, 0.0), through_the_manager=False).port_energies()

        (agreeing_meter,) = agreeing.meters
        assert (agreeing_meter.meter, agreeing_meter.carrier) == ("Meter", ELECTRICITY)
        assert (agreeing_meter.import_output, agreeing_meter.export_output) == ("FromGridInWatt", "ToGridInWatt")
        assert agreeing_meter.import_of_simulated_period_in_kwh == pytest.approx(0.6)
        assert agreeing_meter.export_of_simulated_period_in_kwh == pytest.approx(0.6)
        assert agreeing_meter.agrees is True
        (meter,) = disagreeing.meters
        assert meter.import_of_simulated_period_in_kwh == pytest.approx(0.7)
        assert meter.agrees is False

    def test_a_loop_the_balance_does_not_book_is_still_a_loop_tag(self) -> None:
        """Catches the loop tags being read from the balance's booked loops, which leaves out such an emitter.

        The emitter tags its space-heating loop and books no heat on it, as the heat distribution system without a
        buffer does; it still takes part in the heating, so its tag is in the record.
        """
        column = ("Load", "ElectricityIn", lt.Units.KWH, None, [0.1])
        record = report([column], extra_components=["Emitter"], classes={"Emitter": TaggingEmitter}).port_energies()

        assert record.loop_tags == (LoopTag("Emitter", "space_heating", SPACE_HEATING, supplies=True),)
        assert record.ports == ()

    def test_the_peer_kind_of_the_balance_is_the_record_s(self) -> None:
        """Catches a second peer-kind enum in the balance, which the record's peers would no longer compare with."""
        assert balance_ports.PeerKind is PeerKind


class TestTheFileSpelling:
    """``economic_inputs.json`` keeps the totals and spells every enum by its member name."""

    RECORD = PortEnergies(
        ports=(
            PortEnergy("HeatPump", "ElectricityIn", CONSUMPTION, ELECTRICITY, None, "Meter", PeerKind.METER, 1.2, np.array([1.0, 0.2, 0.0])),
            PortEnergy(
                "DHWStorage",
                "ThermalPowerConsumptionDHW",
                PRODUCTION,
                lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT,
                lt.EnvironmentNode.HOT_WATER_USE,
                "hot water drawn at the taps",
                PeerKind.BOUNDARY,
                3036.6,
            ),
        ),
        loop_tags=(LoopTag("GasBoiler", "space_heating", SPACE_HEATING, supplies=True),),
        meters=(
            MeterEnergy("ElectricityMeter", ELECTRICITY, "ElectricityFromGridInWatt", "ElectricityToGridInWatt", 2500.0, 100.0, agrees=True),
            MeterEnergy("GasMeter", lt.EnergyBalanceCarrier.NATURAL_GAS, "GasFromGrid", None, 12000.0, 0.0, agrees=True),
        ),
    )

    def test_the_record_round_trips_without_its_steps(self) -> None:
        """Catches a field the file loses, and an enum written by its value, which another reader would not find."""
        written = self.RECORD.to_json()
        read = PortEnergies.from_json(written)

        assert read == self.RECORD
        assert read.ports[0].energy_per_step_in_kwh is None
        assert written["ports"][0] == {
            "subject": "HeatPump",
            "port": "ElectricityIn",
            "role": "CONSUMPTION",
            "carrier": "ELECTRICITY",
            "environment": None,
            "peer": "Meter",
            "peer_kind": "METER",
            "energy_of_simulated_period_in_kwh": 1.2,
        }
        assert written["ports"][1]["environment"] == "HOT_WATER_USE"
        assert written["meters"][1]["export_output"] is None

    def test_a_record_without_lists_reads_as_empty(self) -> None:
        """A run in which nothing declares a port writes empty lists; a reader must not need them."""
        assert PortEnergies.from_json({}) == PortEnergies()

    @pytest.mark.parametrize(
        "change, refusal",
        [
            ({"carrier": "electricity"}, "'electricity' is not a member name of EnergyBalanceCarrier"),
            ({"role": None}, "None is not a member name of EnergyRole"),
            ({"peer_kind": "NEIGHBOUR"}, "'NEIGHBOUR' is not a member name of PeerKind"),
        ],
    )
    def test_a_port_spelled_otherwise_is_refused(self, change: Dict[str, Any], refusal: str) -> None:
        """Catches a file in another spelling being read as a different carrier, role or peer, or silently as None."""
        raw = {**self.RECORD.ports[0].to_json(), **change}
        with pytest.raises(ValueError, match=refusal):
            PortEnergy.from_json(raw)

    def test_a_flag_that_is_not_a_boolean_is_refused(self) -> None:
        """Catches ``"false"`` read as true, which would make a disagreeing meter or a receiving loop end look otherwise."""
        with pytest.raises(ValueError, match="agrees='false'"):
            MeterEnergy.from_json({**self.RECORD.meters[0].to_json(), "agrees": "false"})
        with pytest.raises(ValueError, match="supplies=1"):
            LoopTag.from_json({**self.RECORD.loop_tags[0].to_json(), "supplies": 1})


class TestMemberNamed:
    """``PortEnergies.member_named`` reads an enum by its member name and nothing else."""

    def test_a_member_name_gives_the_member(self) -> None:
        """The normal case: the name of the member, in capitals."""
        assert PortEnergies.member_named(lt.EnergyBalanceCarrier, "DISTRICT_HEAT") is lt.EnergyBalanceCarrier.DISTRICT_HEAT

    @pytest.mark.parametrize("name", ["district_heat", "", 3, None])
    def test_a_value_an_empty_text_or_no_text_is_refused_with_the_names_it_could_be(self, name: Any) -> None:
        """Catches the value spelling being accepted, and a number or None being looked up at all."""
        with pytest.raises(ValueError, match="expected one of ELECTRICITY, "):
            PortEnergies.member_named(lt.EnergyBalanceCarrier, name)


class TestTheWayIn:
    """The simulator hands the cost engine the frozen ``EconomicsInput`` carrying the balance's port energies."""

    def test_the_cost_engine_gets_the_balance_s_record(self) -> None:
        """Catches the cost engine being called without the record, or with one the balance did not compute."""
        import pandas as pd

        from hisim.contracts.economics_input import EconomicsInput
        from hisim.contracts.run_record import PostProcessingInput, RunParameters
        from hisim.simulator import Simulator

        balance = house(through_the_manager=False)
        parameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=900)
        simulator = Simulator(
            module_directory=".",
            module_filename="test_port_energies",
            my_simulation_parameters=parameters,
        )
        run_record = PostProcessingInput(
            results=pd.DataFrame(),
            outputs=(),
            components=(),
            run_parameters=RunParameters.from_simulation_parameters(parameters),
        )
        economics_input = simulator.freeze_economics_input(
            run_record=run_record,
            port_energies=balance.port_energies(),
        )
        with mock.patch("hisim.economics.bridge.compute_lifecycle_costs") as engine:
            Simulator.compute_lifecycle_costs(economics_input)

        passed = engine.call_args.args[0]
        assert isinstance(passed, EconomicsInput)
        assert passed.port_energies == balance.port_energies()


class TestTheEnergyThatWentIntoHeating:
    """The heat part of a port of a device with two useful outputs is a part of what the port consumed."""

    @staticmethod
    def port(role: lt.EnergyRole, heat_in_kwh: float) -> PortEnergy:
        """A port with 17 kWh of electricity, `heat_in_kwh` of which went into heating."""
        return PortEnergy(
            "AirConditioner", "Power", role, ELECTRICITY, None, "Meter", PeerKind.METER, 17.0, heat_energy_of_simulated_period_in_kwh=heat_in_kwh
        )

    @pytest.mark.parametrize("heat_in_kwh", [0.0, 11.0, 17.0, 17.0 + 1e-9])
    def test_a_part_of_the_consumption_is_kept_in_the_file(self, heat_in_kwh: float) -> None:
        """From nothing to everything, with the rounding of a sum over a year."""
        port = self.port(CONSUMPTION, heat_in_kwh)
        assert PortEnergy.from_json(port.to_json()) == port

    @pytest.mark.parametrize("role, heat_in_kwh", [(CONSUMPTION, 18.0), (CONSUMPTION, -1.0), (CONSUMPTION, float("nan")), (PRODUCTION, 5.0)])
    def test_anything_else_is_refused(self, role: lt.EnergyRole, heat_in_kwh: float) -> None:
        """More than was taken, less than nothing, no number, or a part of what the port gave out."""
        with pytest.raises(ValueError, match="no part of the electricity or fuel it took"):
            self.port(role, heat_in_kwh)

    def test_a_part_of_heat_or_of_cooling_is_refused(self) -> None:
        """Only what a meter bills is split between heating and the other output."""
        with pytest.raises(ValueError, match="no part of the electricity or fuel it took"):
            replace(self.port(CONSUMPTION, 5.0), carrier=lt.EnergyBalanceCarrier.COOLING)

    @pytest.mark.parametrize("energy_in_kwh", [float("nan"), float("inf")])
    def test_an_energy_that_is_no_number_is_refused(self, energy_in_kwh: float) -> None:
        """A damaged file would otherwise share out a bill by it."""
        with pytest.raises(ValueError, match="AirConditioner.Power is .* a finite number"):
            replace(self.port(CONSUMPTION, 5.0), energy_of_simulated_period_in_kwh=energy_in_kwh)


def test_two_meters_of_one_carrier_each_count_their_own_devices() -> None:
    """A house and its wallbox may each have a meter: every meter agrees with the devices it reads, and with no other."""
    columns: List[Column] = [
        ("Fridge", "ElectricityIn", lt.Units.WATT, EnergyPort(CONSUMPTION, ELECTRICITY), [400.0, 800.0]),
        ("Wallbox", "ElectricityIn", lt.Units.WATT, EnergyPort(CONSUMPTION, ELECTRICITY), [4000.0, 0.0]),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [400.0, 800.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0, 0.0]),
        ("CarMeter", "FromGridInWatt", lt.Units.WATT, None, [4000.0, 0.0]),
        ("CarMeter", "ToGridInWatt", lt.Units.WATT, None, [0.0, 0.0]),
    ]
    balance_report = report(
        columns,
        inputs={"Meter": [wired_input("In", "Fridge", "ElectricityIn")], "CarMeter": [wired_input("In", "Wallbox", "ElectricityIn")]},
        classes={"Meter": Meter, "CarMeter": Meter},
    )
    meters = balance_report.port_energies().meters
    # 1200 W and 4000 W over a quarter of an hour.
    assert [(meter.meter, meter.import_of_simulated_period_in_kwh, meter.agrees) for meter in meters] == [
        ("Meter", pytest.approx(0.3), True),
        ("CarMeter", pytest.approx(1.0), True),
    ]

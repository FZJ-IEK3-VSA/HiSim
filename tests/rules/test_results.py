"""Direct tests of the rules after the run: each rule on a hand-built result table or balance, with its fault and without.

The balances are those of the energy-balance tests (``tests/test_energy_balance.py``, ``tests/test_energy_port_hydronic.py``):
a few outputs that declare energy ports, the columns they fill, and stand-ins for the components carrying their
wiring. The rules read them as the run's balance (``RunResults.energy_balance``); the finite-results rule reads the
table itself.
"""

import math
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd
import pytest
from dataclasses_json import dataclass_json

from hisim import hydronics, loadtypes as lt
from hisim.component import ComponentOutput, PhysicsComponent, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.contracts.energy_ports import EnergyPort, FluidLoop, FluidLoopError, LoopFluid, LoopQuantity, MeteredExchange
from hisim.contracts.setup_kind import SetupKind
from hisim.postprocessing.energy_balance import EnergyBalanceReport
from hisim.postprocessing.energy_balance.ports import LoopColumns
from hisim.setup_rules.hooks import RuleHooks
from hisim.setup_rules.registry import SetupRuleRegistry
from hisim.setup_rules.results import (
    AllRows,
    ColumnsReadable,
    ComponentBalanceCloses,
    ComponentDeclared,
    EnergyBalanceError,
    EnergyBalanceRule,
    Finite,
    FluidLoopConservationError,
    FluidLoopEnergyConserved,
    FluidLoopMassConserved,
    HeatingOnlyLoopNeverCools,
    LinkCloses,
    LoopFaults,
    NonFiniteColumn,
    NonFiniteResultsError,
    NoPortOnANode,
    PortFinite,
    PortLinked,
)
from hisim.setup_rules.rule import RuleStage, SetupRuleViolation, Skip
from hisim.setup_rules.subjects import RunResults
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from tests import functions_for_testing as fft
from tests.rules.test_energy_ports import ExemptController
from tests.test_energy_balance import CONSUMPTION, PRODUCTION, SH, Column, Manager, Meter, chain, report, vessel, wired_input
from tests.test_energy_port_hydronic import LoopRig
from tests.test_fluid_loops import Member

pytestmark = pytest.mark.base


class Table:
    """Hand-built result tables of one component, ``Table``, whose outputs are ``Column0``, ``Column1`` and so on."""

    @staticmethod
    def outputs(count: int, may_be_non_finite: bool = False) -> List[ComponentOutput]:
        """``count`` outputs in °C; ``may_be_non_finite`` declares them allowed to hold NaN."""
        return [
            ComponentOutput(
                "Table", f"Column{index}", lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, component_id=ComponentID(name="Table"),
                may_be_non_finite=may_be_non_finite,
            )
            for index in range(count)
        ]

    @staticmethod
    def no_balance() -> EnergyBalanceReport:
        """Stands for the run's energy balance, which the finite-results rule never reads."""
        raise AssertionError("the finite-results rule reads no energy balance")

    @classmethod
    def subject(cls, values: List[List[float]], outputs: List[ComponentOutput]) -> RunResults:
        """The results of a run whose table holds ``values`` (one list per column), four 15-minute steps long at most."""
        index = pd.date_range("2021-01-01", periods=len(values[0]) if values else 0, freq="900s")
        table = pd.DataFrame({f"c{position}": column for position, column in enumerate(values)}, index=index)
        return RunResults(results=table, outputs=tuple(outputs), components=(), timesteps=len(table), read_energy_balance=cls.no_balance)


def codes_and_places(faults: Any) -> List[Any]:
    """The code, component and port of each fault."""
    return [(fault.code, fault.component, fault.port) for fault in faults]


class TestFinite:
    """``AR-01``: every result column is finite unless its output declares otherwise, one column per output."""

    def test_a_nan_column_is_a_fault_naming_it_and_a_clean_table_none(self) -> None:
        """Catches a NaN that passes into the KPIs unnoticed, and a refusal of a clean table."""
        (fault,) = Finite().check(Table.subject([[1.0, math.nan, 3.0], [1.0, 2.0, 3.0]], Table.outputs(2)))

        assert codes_and_places([fault]) == [("AR-01", "Table", "Column0")]
        assert "Table # Column0 [°C]: NaN or infinite from step 1 (2021-01-01 00:15:00), in 1 of 3 steps" in fault.message
        assert "add_output(..., may_be_non_finite=True)" in fault.message
        assert not Finite().check(Table.subject([[1.0, 2.0, 3.0]], Table.outputs(1)))

    def test_a_column_that_declares_it_may_hold_nan(self) -> None:
        """Catches a refusal of an output whose NaN is its meaning, a quantity undefined while a device stands still."""
        assert not Finite().check(Table.subject([[math.nan, math.nan]], Table.outputs(1, may_be_non_finite=True)))

    def test_a_table_that_does_not_fit_its_outputs_is_one_fault(self) -> None:
        """Catches a column read against the wrong output, which would name the wrong column."""
        (fault,) = Finite().check(Table.subject([[1.0], [2.0]], Table.outputs(1)))

        assert fault.message.startswith("The result table has 2 columns for 1 outputs.")

    def test_non_finite_columns_finds_infinities_and_clears_an_overflowing_sum(self) -> None:
        """Catches a check that only looks for NaN, or takes a finite column's overflowing sum for a fault."""
        results = pd.DataFrame({"a": [1.0, math.inf, 3.0, -math.inf], "b": [1e308, 1e308, 1e308, 1e308]})

        found = Finite.non_finite_columns(results, Table.outputs(2))

        assert [(column.output.field_name, column.first_step, column.steps) for column in found] == [("Column0", 1, 2)]

    def test_a_non_finite_column_describes_its_first_bad_step_and_count(self) -> None:
        """Catches a line that names the last bad step, or counts against the wrong total."""
        column = NonFiniteColumn(output=Table.outputs(1)[0], first_step=4, first_time="2021-01-01 01:00:00", steps=2)

        assert column.describe(96) == "Table # Column0 [°C]: NaN or infinite from step 4 (2021-01-01 01:00:00), in 2 of 96 steps"

    def test_its_faults_raise_non_finite_results_error_and_the_balance_waits(self) -> None:
        """Catches a balance read from a NaN table, and an error an ``except NonFiniteResultsError`` would miss."""
        subject = Table.subject([[math.nan]], Table.outputs(1))

        with pytest.raises(NonFiniteResultsError) as raised:
            SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, subject, SetupKind.RESIDENTIAL)

        assert [fault.code for fault in raised.value.faults] == ["AR-01"]
        assert Skip("AR-07", ("AR-01",)) in raised.value.skipped and Skip("AR-03", ("AR-07", "AR-08")) in raised.value.skipped


class TestAllRows:
    """``AR-02``: the table has a row for every step."""

    def test_a_table_short_of_a_step_is_a_fault_and_a_whole_one_none(self) -> None:
        """Catches totals of part of a run stated as the whole run, and a refusal of a whole table."""
        subject = Table.subject([[1.0, 2.0]], Table.outputs(1))
        short = RunResults(results=subject.results, outputs=subject.outputs, components=(), timesteps=3, read_energy_balance=Table.no_balance)

        (fault,) = AllRows().check(short)

        assert fault.code == "AR-02"
        assert fault.message.startswith("not all lines were generated: the result table has 2 rows for 3 steps")
        assert not AllRows().check(subject)

    def test_the_balance_waits_for_it(self) -> None:
        """Catches a balance read from a table that is not the run's whole window."""
        short = RunResults(results=pd.DataFrame(), outputs=(), components=(), timesteps=4, read_energy_balance=Table.no_balance)

        with pytest.raises(SetupRuleViolation) as raised:
            SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, short, SetupKind.RESIDENTIAL)

        assert [fault.code for fault in raised.value.faults] == ["AR-02"]
        assert Skip("AR-07", ("AR-02",)) in raised.value.skipped


class TestPortFinite:
    """``AR-03``: every declared port is finite in every step."""

    def test_a_port_that_is_nan_is_a_fault_and_a_finite_one_none(self) -> None:
        """Catches a balance read from a NaN port, and a refusal of a finite one."""
        columns: List[Column] = [
            ("Pipe", "In", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), [1.0, math.nan]),
            ("Pipe", "Out", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [1.0, 1.0]),
        ]

        (fault,) = PortFinite().check(fft.AfterRunRules.subject(report(columns)))

        assert codes_and_places([fault]) == [("AR-03", "Pipe", "In")]
        assert "energy port Pipe.In (consumption, space_heating_heat) is NaN or infinite at step 1" in fault.message
        assert not PortFinite().check(fft.AfterRunRules.subject(report(vessel(4000.0, 700.0, 200.0, 250.0))))

    def test_the_rules_of_the_balance_wait_for_it(self) -> None:
        """Catches a residual of NaN reported as a balance that does not close."""
        columns: List[Column] = [("Pipe", "In", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), [math.nan])]

        findings = SetupRuleRegistry.collect().findings(RuleStage.AFTER_RUN, fft.AfterRunRules.subject(report(columns)), SetupKind.RESIDENTIAL)

        assert [fault.code for fault in findings.faults] == ["AR-03"]
        assert {skip.code for skip in findings.skipped} == {"AR-04", "AR-05", "AR-06", "AR-09", "AR-10", "AR-11", "MT-01", "MT-02"}
        assert findings.violation_type is EnergyBalanceError


class TestComponentBalanceCloses:
    """``AR-04``: every declared component closes its balance."""

    def test_a_leaking_component_is_a_fault_and_a_closing_one_none(self) -> None:
        """Catches energy that vanishes in a component, and a refusal of one that conserves it."""
        (fault,) = ComponentBalanceCloses().check(fft.AfterRunRules.subject(report(vessel(4000.0, 300.0, 200.0, 150.0))))

        assert codes_and_places([fault]) == [("AR-04", "Tank", None)]
        assert "component Tank (SimpleNamespace): residual 0.5 kWh (50 % of 1 kWh throughput)" in fault.message
        assert "(tolerance: 1e-06 kWh or, if that is more, 0.1 % of the throughput over the run" in fault.message
        assert not ComponentBalanceCloses().check(fft.AfterRunRules.subject(report(vessel(4000.0, 700.0, 200.0, 250.0))))

    def test_describe_names_the_worst_step_or_none(self) -> None:
        """Catches a sentence that loses the worst step of a failing balance, or invents one for a balance without it."""
        (leaking,) = report(vessel(4000.0, 300.0, 200.0, 150.0)).balances
        (closing,) = report(vessel(4000.0, 700.0, 200.0, 250.0)).balances

        assert ComponentBalanceCloses.describe(leaking, "2021-01-01T00:00:00").endswith(
            "1 steps beyond tolerance, worst step 0 (2021-01-01T00:00:00): residual 0.5 kWh of 1 kWh throughput"
        )
        assert ComponentBalanceCloses.describe(closing, None).endswith("0 steps beyond tolerance, worst no step")


class TestLinkCloses:
    """``AR-05``: every transfer between declared components is booked by both, alike."""

    def test_a_link_whose_sides_disagree_is_a_fault_and_one_that_agrees_none(self) -> None:
        """Catches heat that appears or vanishes on a wire, and a refusal of a wire whose two ends agree."""
        (fault,) = LinkCloses().check(fft.AfterRunRules.subject(chain(received_watt_hour=600.0)))

        assert codes_and_places([fault]) == [("AR-05", "Tank", None)]
        assert "link Tank -> Loop (space_heating_heat): Tank sends 0.7 kWh, Loop receives 0.6 kWh" in fault.message
        assert not LinkCloses().check(fft.AfterRunRules.subject(chain()))


class TestLoopFaults:
    """``AR-06``: the loop rules hold after the run, and no open end pumps water."""

    @staticmethod
    def open_boiler(flow_in_kg_per_second: float) -> EnergyBalanceReport:
        """A boiler supplying a loop whose return input is not connected, pumping ``flow_in_kg_per_second``."""
        return LoopRig.report(
            LoopRig.boiler_columns(flow_in_kg_per_second), {"Boiler": [LoopRig.wired("Return", None, None)]}, {"Boiler": [LoopRig.SUPPLY_END]}
        )

    def test_an_open_end_that_pumps_is_a_fault_and_a_paired_loop_none(self) -> None:
        """Catches pumped water whose heat goes nowhere the balance sees, and a refusal of a paired loop or an idle end."""
        (fault,) = LoopFaults().check(fft.AfterRunRules.subject(self.open_boiler(0.1)))

        assert codes_and_places([fault]) == [("AR-06", "Boiler", "Flow")]
        assert fault.message.startswith("loop: Boiler pumps water through its loop 'space_heating'")
        assert not LoopFaults().check(fft.AfterRunRules.subject(self.open_boiler(0.0)))
        assert not LoopFaults().check(fft.AfterRunRules.subject(LoopRig.paired()))

    def test_an_end_on_an_exempt_component_is_a_fault_after_the_run_too(self) -> None:
        """Catches a table read without the build's ``EP-03`` refused by a bare ``ValueError`` instead of a fault."""
        columns = LoopRig.boiler_columns() + [("Tank", "Return", lt.Units.CELSIUS, None, 50.0)]
        outputs = LoopRig.outputs_of(columns)
        boiler, tank = LoopRig.stand_ins(
            outputs, {"Boiler": [LoopRig.wired("Return", "Tank", "Return")], "Tank": LoopRig.tank_inputs()},
            {"Boiler": [LoopRig.SUPPLY_END], "Tank": [LoopRig.RECEIVING_END]},
        )
        table = pd.DataFrame([[value for *_, value in columns]], index=pd.date_range("2021-01-01", periods=1, freq="900s"))
        balance = EnergyBalanceReport(table, outputs, [boiler, ExemptController(tank)], LoopRig.SECONDS_PER_TIMESTEP)

        faults = LoopFaults().check(fft.AfterRunRules.subject(balance))

        assert ("AR-06", "Tank", None) in codes_and_places(faults)
        assert any("Tank declares the fluid loop 'space_heating', but it is exempt" in fault.message for fault in faults)


class TestColumnsReadable:
    """``AR-07``: every column a port, a loop or a meter names can be read, every loop's flow and step too."""

    def test_a_negative_flow_is_a_fault_and_the_loop_left_out(self) -> None:
        """Catches a negative flow refused by a bare error that names no loop, or booked as heat flowing back."""
        columns = LoopRig.boiler_columns(-0.1) + LoopRig.tank_columns()
        balance = LoopRig.report(
            columns, {"Boiler": [LoopRig.wired("Return", "Tank", "Return")], "Tank": LoopRig.tank_inputs()},
            {"Boiler": [LoopRig.SUPPLY_END], "Tank": [LoopRig.RECEIVING_END]},
        )

        (fault,) = ColumnsReadable().check(fft.AfterRunRules.subject(balance))

        assert codes_and_places([fault]) == [("AR-07", "Boiler", "Flow")]
        assert "the loop Boiler.Flow of Boiler: mass_flow_kg_per_s must be >= 0 kg/s, got -0.1 in step 0." in fault.message
        assert all(series.loop_columns is None for series in balance.declared.all_series())
        assert not ColumnsReadable().check(fft.AfterRunRules.subject(LoopRig.paired()))

    def test_a_meter_naming_an_output_it_does_not_have_is_a_fault(self) -> None:
        """Catches a meter reading taken from a column that is not there, which raised a bare error before."""

        class Misnamed(Meter):
            """A meter whose exchange names an import output it does not publish."""

            def metered_exchanges(self) -> Any:
                """The grid import, on an output the meter does not have."""
                return (MeteredExchange(lt.EnergyBalanceCarrier.ELECTRICITY, "NoSuchOutput"),)

        balance = report([("Meter", "FromGridInWatt", lt.Units.WATT, None, [0.0])], classes={"Meter": Misnamed})

        (fault,) = ColumnsReadable().check(fft.AfterRunRules.subject(balance))

        assert codes_and_places([fault]) == [("AR-07", "Meter", "NoSuchOutput")]
        assert fault.message.startswith("Meter declares that it meters electricity on its output NoSuchOutput, which it does not have.")
        assert not balance.meter_check.balances

    def test_refusal_names_a_negative_flow_or_a_step_that_is_not_positive(self) -> None:
        """Catches the balance and the hydronic arithmetic disagreeing on what a loop's heat cannot be derived for."""
        negative = LoopColumns.refusal(np.array([0.1, -0.1]), 900.0)
        empty_step = LoopColumns.refusal(np.array([0.1]), 0.0)

        assert isinstance(negative, hydronics.NegativeMassFlowError) and "got -0.1 in step 1" in str(negative)
        assert isinstance(empty_step, hydronics.NonPositiveTimestepError)
        assert LoopColumns.refusal(np.array([0.0, 0.1]), 900.0) is None


class TestNoPortOnANode:
    """``AR-08``: neither an exempt component nor a meter declares an energy port."""

    def test_a_port_on_a_controller_is_a_fault_and_one_on_a_device_none(self) -> None:
        """Catches a controller's port booked on a node that moves no energy, and a refusal of a device's port."""
        port = EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.ELECTRICITY)
        balance = report(
            [("Tank", "HeatOut", lt.Units.KWH, None, [1.0])],
            inputs={"EMS": [wired_input("Power", "Tank", "HeatOut", port)]}, extra_components=["EMS"], classes={"EMS": Manager},
        )

        (fault,) = NoPortOnANode().check(fft.AfterRunRules.subject(balance))

        assert codes_and_places([fault]) == [("AR-08", "EMS", "Power")]
        assert "EMS declares the energy port Power, but it is exempt from the energy balance" in fault.message
        assert not NoPortOnANode().check(fft.AfterRunRules.subject(report(vessel(4000.0, 700.0, 200.0, 250.0))))

    def test_the_balance_rules_wait_for_it(self) -> None:
        """Catches a balance judged although it left a port out."""
        balance = report([("EMS", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.ELECTRICITY), [1.0])], classes={"EMS": Manager})

        with pytest.raises(EnergyBalanceError) as raised:
            fft.AfterRunRules.refuse(balance)

        assert [fault.code for fault in raised.value.faults] == ["AR-08"]
        assert Skip("AR-03", ("AR-08",)) in raised.value.skipped


class TestPortLinked:
    """``AR-09``: a port that moves energy has a peer; it refuses every run but a demo's."""

    @staticmethod
    def heater_without_peers() -> EnergyBalanceReport:
        """A heater whose two space-heating ports no component reads and whose carrier has no boundary default."""
        return report([("Heater", "Heat", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [0.1]), ("Heater", "Gas", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), [0.1])])

    def test_an_unread_port_is_a_fault_and_one_with_a_boundary_none(self) -> None:
        """Catches energy drawn to nowhere, and a fault for a port its carrier's boundary node takes."""
        unread = EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.ELECTRICITY)
        (fault,) = PortLinked().check(fft.AfterRunRules.subject(report([("Pump", "Power", lt.Units.KWH, unread, [0.1])])))
        outdoors = EnergyPort(PRODUCTION, SH, environment=lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS)

        assert codes_and_places([fault]) == [("AR-09", "Pump", "Power")]
        assert "the energy port Pump.Power (consumption, electricity, 0.1 kWh) has no peer" in fault.message
        assert not PortLinked().check(fft.AfterRunRules.subject(report([("Heater", "Heat", lt.Units.KWH, outdoors, [0.1])])))
        assert PortLinked.ENFORCED

    @pytest.mark.parametrize("kind", [SetupKind.RESIDENTIAL, SetupKind.COMMERCIAL, SetupKind.PLANT])
    def test_every_kind_but_a_demo_is_refused(self, kind: SetupKind) -> None:
        """Catches an unlinked port that a house, an office or a plant runs with, and the waiver reaching a kind it does not name."""
        with pytest.raises(EnergyBalanceError, match=r"AR-09 port-linked: the energy port Heater\.Gas"):
            fft.AfterRunRules.refuse(self.heater_without_peers(), kind)

    def test_a_demo_runs_with_an_unlinked_port(self) -> None:
        """Catches the rule refusing a demonstration whose occupancy runs without a building; the port stays in the report."""
        balance = self.heater_without_peers()

        findings = SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, fft.AfterRunRules.subject(balance), SetupKind.DEMO)

        assert not findings.faults and "AR-09" not in {fault.code for fault in findings.logged}
        assert [series.name for series in balance.declared.unlinked()] == ["Heater.Heat", "Heater.Gas"]

    def test_without_its_waiver_the_rule_refuses_the_demo_too(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Catches a demo that passes because the rule skips it some other way, not because of the waiver it declares."""
        monkeypatch.setattr(PortLinked, "WAIVED_FOR", MappingProxyType({}))

        with pytest.raises(EnergyBalanceError, match=r"AR-09 port-linked: the energy port Heater\.Gas"):
            fft.AfterRunRules.refuse(self.heater_without_peers(), SetupKind.DEMO)

    def test_the_waiver_states_its_reason(self) -> None:
        """Catches a waiver for another kind, or one whose reason drifted from the owner's decision of 2026-11-07."""
        assert PortLinked.WAIVED_FOR == {
            SetupKind.DEMO: "a demo may run an occupancy without a building; the room heat it does not place is reported as unlinked"
        }


class TestComponentDeclared:
    """``AR-10``: every component declares ports, is exempt or is a meter; enforced on every kind except demo."""

    @staticmethod
    def balance_with_undeclared() -> EnergyBalanceReport:
        """A vessel that closes plus an undeclared ``Weather`` stand-in."""
        return report(vessel(4000.0, 700.0, 200.0, 250.0), extra_components=["Weather"])

    def test_a_component_without_ports_is_a_fault_and_a_declared_one_none(self) -> None:
        """Catches an undeclared component missed by AR-10, and a fault for a component that declares its ports."""
        columns = vessel(4000.0, 700.0, 200.0, 250.0)

        (fault,) = ComponentDeclared().check(fft.AfterRunRules.subject(self.balance_with_undeclared()))

        assert codes_and_places([fault]) == [("AR-10", "Weather", None)]
        assert "Weather (SimpleNamespace) declares no energy port and states no reason to be exempt" in fault.message
        assert not ComponentDeclared().check(fft.AfterRunRules.subject(report(columns)))

    @pytest.mark.parametrize("kind", [kind for kind in SetupKind if kind is not SetupKind.DEMO])
    def test_an_undeclared_component_refuses_every_non_demo_kind(self, kind: SetupKind) -> None:
        """Catches a run of any kind but a demo's that slips past AR-10 with an undeclared component."""
        with pytest.raises(EnergyBalanceError, match=r"AR-10 component-declared: Weather"):
            fft.AfterRunRules.refuse(self.balance_with_undeclared(), kind)

    def test_a_demo_runs_with_an_undeclared_component(self) -> None:
        """Catches AR-10 refusing a demo setup whose illustrative components declare no energy ports."""
        balance = self.balance_with_undeclared()

        findings = SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, fft.AfterRunRules.subject(balance), SetupKind.DEMO)

        assert not findings.faults and "AR-10" not in {fault.code for fault in findings.logged}
        assert list(balance.declared.undeclared) == ["Weather"]

    def test_without_its_waiver_the_rule_refuses_the_demo_too(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Catches a demo that passes for another reason rather than the declared waiver."""
        monkeypatch.setattr(ComponentDeclared, "WAIVED_FOR", MappingProxyType({}))

        with pytest.raises(EnergyBalanceError, match=r"AR-10 component-declared: Weather"):
            fft.AfterRunRules.refuse(self.balance_with_undeclared(), SetupKind.DEMO)

    def test_the_post_processing_judges_the_run_by_its_own_kind(self, tmp_path: Path) -> None:
        """Catches a post-processing that hands the rules another kind than the run's: a plant is refused, a demo is not."""
        subject = fft.AfterRunRules.subject(self.balance_with_undeclared())

        with pytest.raises(EnergyBalanceError, match=r"AR-10 component-declared: Weather"):
            RuleHooks.judge_results(fft.AfterRunRules.post_processing(str(tmp_path), export=False, kind=SetupKind.PLANT), subject)
        judged = RuleHooks.judge_results(fft.AfterRunRules.post_processing(str(tmp_path), export=False, kind=SetupKind.DEMO), subject)

        assert judged is subject.energy_balance


class TestHeatingOnlyLoopNeverCools:
    """``AR-11``: no supplier of a loop that may not cool removes heat from its fluid beyond the noise."""

    @staticmethod
    def one_step(return_temperature_in_celsius: float, *, may_cool: bool = False, flow_may_be_non_finite: bool = False) -> RunResults:
        """Return one step in which the boiler sends 0.1 kg/s at 60 °C to the distribution system, which returns it as given."""
        return LoopConservationRig.subject(
            hds_flows=[0.1], boiler_flows=[0.1], hds_returns=[return_temperature_in_celsius], boiler_supplies=[60.0],
            boiler_may_cool=may_cool, hds_may_cool=may_cool, flow_may_be_non_finite=flow_may_be_non_finite,
        )

    def test_a_heating_only_loop_that_cools_is_a_fault_at_the_supplier_s_flow(self) -> None:
        """Catches cooling on a loop whose members do not all allow it, and a run that passes with it."""
        with pytest.raises(FluidLoopConservationError, match="AR-11") as raised:
            SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, self.one_step(70.0), SetupKind.DEMO)

        assert codes_and_places(raised.value.faults) == [("AR-11", "boiler", "FlowOut")]
        assert isinstance(raised.value, EnergyBalanceError)
        assert HeatingOnlyLoopNeverCools.ENFORCED and HeatingOnlyLoopNeverCools.REQUIRES == frozenset({"AR-03"})

    @pytest.mark.parametrize(
        ("heat_removed_in_watt", "may_cool", "faults"), [(0.99, False, 0), (1.01, False, 1), (4180.0, True, 0), (math.inf, False, 1)]
    )
    def test_only_cooling_beyond_one_watt_that_the_loop_forbids_is_a_fault(self, heat_removed_in_watt: float, may_cool: bool, faults: int) -> None:
        """Catches a refused cooling loop, convergence noise refused as cooling, and an infinite heat passed."""
        subject = self.one_step(60.0 + heat_removed_in_watt / (0.1 * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K), may_cool=may_cool)

        assert len(HeatingOnlyLoopNeverCools().check(subject)) == faults

    @pytest.mark.parametrize(
        ("with_pipe", "boiler_may_cool", "hds_may_cool", "pipe_may_cool", "forbidding"),
        [
            (False, False, False, True, "hds.distribution, boiler.space_heating say"),
            (False, True, False, True, "hds.distribution says"),
            (False, False, True, True, "boiler.space_heating says"),
            (True, True, False, True, "hds.distribution says"),
            (True, True, True, False, "pipe.series says"),
        ],
    )
    def test_the_fault_names_the_loop_and_every_member_that_forbids_cooling(
        self, with_pipe: bool, boiler_may_cool: bool, hds_may_cool: bool, pipe_may_cool: bool, forbidding: str
    ) -> None:
        """Catches a loop named after its supplier, and a member that is not asked, also one the balance does not book."""
        subject = LoopConservationRig.subject(
            hds_flows=[0.27, 0.27, 0.27], boiler_flows=[0.27, 0.27, 0.27], hds_returns=[45.0, 55.0, 65.0], boiler_supplies=[55.0, 45.0, 45.0],
            boiler_may_cool=boiler_may_cool, hds_may_cool=hds_may_cool, with_pipe=with_pipe, pipe_may_cool=pipe_may_cool,
        )

        with pytest.raises(FluidLoopConservationError) as raised:
            SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, subject, SetupKind.DEMO)

        (fault,) = raised.value.faults
        assert (fault.code, fault.component) == ("AR-11", "boiler")
        assert fault.message.startswith(
            f"the loop hds.distribution heats only ({forbidding} may_cool=False), and its supplier boiler removed heat from the "
            "fluid in 2 steps, first 11,286 W in step 1 (2021-01-01T00:15:00), up to 22,572 W"
        )

    @pytest.mark.parametrize("with_pipe", [False, True])
    def test_a_loop_whose_every_member_may_cool_cools(self, with_pipe: bool) -> None:
        """Catches a heat pump that cools the house through a loop made for it, and is refused."""
        subject = LoopConservationRig.subject(
            hds_flows=[0.27], boiler_flows=[0.27], hds_returns=[55.0], boiler_supplies=[45.0], boiler_may_cool=True, hds_may_cool=True, with_pipe=with_pipe,
        )

        assert not SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, subject, SetupKind.DEMO).faults


@dataclass_json
@dataclass
class _LoopFixtureConfig(ConfigBase):
    """Configuration for a minimal two-component fluid-loop simulation fixture."""

    MAIN_CLASS: ClassVar[str] = f"{__name__}._LoopFixtureComponent"

    component_id: ComponentID
    loop_name: str
    pumps: bool
    supplies: bool
    published_flow_in_kg_per_second: float
    published_temperature_in_celsius: float
    booked_heat_in_watt: Optional[float] = None


class _LoopFixtureComponent(PhysicsComponent):
    """Minimal physics member of a fluid loop for end-to-end ``Simulator`` conservation tests."""

    MODELS_NO_DEVICE: ClassVar[bool] = True

    def __init__(self, my_simulation_parameters: SimulationParameters, config: _LoopFixtureConfig) -> None:
        """Declare the four tagged fluid-loop channels on this fixture component."""
        self.config: _LoopFixtureConfig = config
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=DisplayConfig(),
        )
        loop = FluidLoop(
            config.loop_name,
            carrier=SH,
            fluid=LoopFluid.WATER,
            supplies=config.supplies,
            may_cool=False,
            pumps=config.pumps,
        )
        self.flow_in = self.add_input(self.component_name, "FlowIn", lt.LoadTypes.WARM_WATER, lt.Units.KG_PER_SEC, True, fluid_loop=loop.flow_in)
        self.temp_in = self.add_input(self.component_name, "TemperatureIn", lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, True, fluid_loop=loop.temperature_in)
        self.flow_out = self.add_output(
            self.component_name, "FlowOut", lt.LoadTypes.WARM_WATER, lt.Units.KG_PER_SEC, output_description="flow", fluid_loop=loop.flow_out
        )
        self.temp_out = self.add_output(
            self.component_name, "TemperatureOut", lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, output_description="temperature", fluid_loop=loop.temperature_out
        )
        self.booked_heat: Optional[ComponentOutput] = None
        if config.booked_heat_in_watt is not None:
            self.booked_heat = self.add_output(
                self.component_name, "BookedHeat", lt.LoadTypes.HEATING, lt.Units.WATT, output_description="booked", fluid_loop=loop.booked_heat
            )
        # The power is computed with the member's own flow, so its balance closes only while that is the flow of the loop.
        balance_port = (
            EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT)
            if config.supplies
            else EnergyPort(lt.EnergyRole.LOSS, SH)
        )
        self.booked_power = self.add_output(
            self.component_name, "BookedPower", lt.LoadTypes.HEATING, lt.Units.WATT, output_description="booked", energy_port=balance_port
        )

    def i_save_state(self) -> None:
        """No state to save."""

    def i_restore_state(self) -> None:
        """No state to restore."""

    def i_prepare_simulation(self) -> None:
        """Nothing to prepare."""

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Nothing to double-check per step."""

    def write_to_report(self) -> List[str]:
        """No report lines."""
        return []

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Publish the configured mass flow, temperature, and booked thermal power."""
        stsv.set_output_value(self.flow_out, self.config.published_flow_in_kg_per_second)
        stsv.set_output_value(self.temp_out, self.config.published_temperature_in_celsius)
        t_in = stsv.get_input_value(self.temp_in)
        delta_t = (self.config.published_temperature_in_celsius - t_in) if self.config.supplies else (t_in - self.config.published_temperature_in_celsius)
        stsv.set_output_value(
            self.booked_power,
            self.config.published_flow_in_kg_per_second * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * delta_t,
        )
        if self.booked_heat is not None and self.config.booked_heat_in_watt is not None:
            stsv.set_output_value(self.booked_heat, self.config.booked_heat_in_watt)


class LoopConservationRig:
    """Hand-built runs of one fluid loop: a distribution system that pumps, a boiler that heats, and a pipe between them if asked for."""

    @staticmethod
    def subject(
        *,
        hds_flows: Sequence[float],
        boiler_flows: Sequence[float],
        hds_returns: Sequence[float],
        boiler_supplies: Sequence[float],
        boiler_booked_in_watt: Optional[Sequence[float]] = None,
        hds_booked_in_watt: Optional[Sequence[float]] = None,
        fluid: LoopFluid = LoopFluid.WATER,
        boiler_may_cool: bool = False,
        hds_may_cool: bool = False,
        with_pipe: bool = False,
        pipe_may_cool: bool = True,
        pipe_flows: Optional[Sequence[float]] = None,
        flow_may_be_non_finite: bool = False,
    ) -> RunResults:
        """Return the results of a run of ``hds.distribution`` and ``boiler.space_heating``, both with a closed energy balance.

        The distribution system sends its water to the boiler, through ``pipe.series`` with ``with_pipe``, and gets it
        back. The pipe keeps its loop out of the energy balance and passes the flow on, unless ``pipe_flows`` says
        otherwise. A booked heat, in W, becomes an output its member tags as such.
        """
        hds_loop = FluidLoop("distribution", carrier=SH, fluid=fluid, supplies=False, may_cool=hds_may_cool, pumps=True)
        boiler_loop = FluidLoop("space_heating", carrier=SH, fluid=fluid, supplies=True, may_cool=boiler_may_cool, pumps=False)
        hds = Member.tag(Member.component("hds"), hds_loop)
        boiler = Member.tag(Member.component("boiler"), boiler_loop)
        members = [hds, boiler]
        data: Dict[str, Sequence[float]] = {
            "hds.FlowOut": hds_flows, "hds.TemperatureOut": hds_returns, "boiler.FlowOut": boiler_flows, "boiler.TemperatureOut": boiler_supplies,
        }
        if with_pipe:
            pipe = Member.tag(Member.component("pipe"), FluidLoop("series", carrier=SH, fluid=fluid, supplies=False, may_cool=pipe_may_cool, pumps=False))
            pipe.port_sets_in_the_energy_balance = lambda: ()
            members.insert(1, pipe)
            data["pipe.FlowOut"] = pipe_flows or hds_flows
            data["pipe.TemperatureOut"] = hds_returns
        for upstream, downstream in zip(members, [*members[1:], hds], strict=True):
            Member.link(upstream, downstream)
        for channel in boiler.outputs:
            channel.may_be_non_finite = flow_may_be_non_finite

        heat_in_watt = [
            flow * fluid.specific_heat_j_per_kg_k * (supply - returned)
            for flow, supply, returned in zip(hds_flows, boiler_supplies, hds_returns, strict=True)
        ]
        for component, name, port in (
            (boiler, "HeatIn", EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT)),
            (hds, "HeatLoss", EnergyPort(lt.EnergyRole.LOSS, SH)),
        ):
            component.add_output(component.component_name, name, lt.LoadTypes.HEATING, lt.Units.WATT, output_description=name, energy_port=port)
            data[f"{component.component_name}.{name}"] = heat_in_watt
        for component, name, loop, booked_in_watt in (
            (boiler, "ThermalOutputPowerSh", boiler_loop, boiler_booked_in_watt), (hds, "ThermalPowerDelivered", hds_loop, hds_booked_in_watt),
        ):
            if booked_in_watt is not None:
                component.add_output(
                    component.component_name, name, lt.LoadTypes.HEATING, lt.Units.WATT, output_description=name, fluid_loop=loop.booked_heat
                )
                data[f"{component.component_name}.{name}"] = booked_in_watt

        outputs = tuple(output for member in members for output in member.outputs)
        index = pd.date_range("2021-01-01", periods=len(hds_flows), freq="900s")
        table = pd.DataFrame(
            {str(column): data[f"{output.component_name}.{output.field_name}"] for column, output in enumerate(outputs)}, index=index
        )
        return RunResults(
            results=table,
            outputs=outputs,
            components=tuple(members),
            timesteps=len(table),
            read_energy_balance=lambda: EnergyBalanceReport(table, outputs, members, 900),
        )

    @staticmethod
    def simulator(directory: Path, *, boiler_flow_in_kg_per_second: float, boiler_books_in_watt: Optional[float] = None) -> Any:
        """Return a day's simulation of a distribution system pumping 0.27 kg/s through a boiler that publishes the given flow."""
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        parameters.result_directory = str(directory / "results")
        simulator = Simulator(str(directory), "fluid_loop", parameters)
        simulator.declare_setup_kind(SetupKind.DEMO)
        hds = _LoopFixtureComponent(
            parameters,
            _LoopFixtureConfig(
                component_id=ComponentID("hds"), loop_name="distribution", pumps=True, supplies=False,
                published_flow_in_kg_per_second=0.27, published_temperature_in_celsius=45.0,
            ),
        )
        boiler = _LoopFixtureComponent(
            parameters,
            _LoopFixtureConfig(
                component_id=ComponentID("boiler"), loop_name="space_heating", pumps=False, supplies=True,
                published_flow_in_kg_per_second=boiler_flow_in_kg_per_second, published_temperature_in_celsius=55.0,
                booked_heat_in_watt=boiler_books_in_watt,
            ),
        )
        for component, source in ((boiler, "hds"), (hds, "boiler")):
            component.connect_input("FlowIn", source, "FlowOut")
            component.connect_input("TemperatureIn", source, "TemperatureOut")
            simulator.add_component(component)
        return simulator


class TestFluidLoopMassConserved:
    """``AR-12``: every member of a fluid loop sends on the mass flow that arrives, within 1e-4 kg/s."""

    def test_a_member_with_a_flow_of_its_own_is_named_with_its_first_step(self) -> None:
        """Catches a boiler that publishes 0.359 kg/s on a loop its distribution system pumps with 0.27 kg/s."""
        subject = LoopConservationRig.subject(
            hds_flows=[0.27] * 4, boiler_flows=[0.27, 0.359, 0.359, 0.359], hds_returns=[45.0] * 4, boiler_supplies=[55.0] * 4,
        )

        with pytest.raises(FluidLoopConservationError) as raised:
            SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, subject, SetupKind.DEMO)

        boiler_fault, hds_fault = raised.value.faults
        assert codes_and_places(raised.value.faults) == [("AR-12", "boiler", "FlowOut"), ("AR-12", "hds", "FlowOut")]
        loop = "Loop 'hds.distribution' (hds.distribution, boiler.space_heating): member "
        assert boiler_fault.message.startswith(
            loop + "'boiler' sent 0.359 kg/s in step 1 (2021-01-01T00:15:00) where 0.27 kg/s arrived, and so in 3 of 4 steps. "
            "It does not pump the loop, so it has to pass the flow on unchanged"
        )
        assert hds_fault.message.startswith(
            loop + "'hds' sent 0.27 kg/s in step 1 (2021-01-01T00:15:00) where 0.359 kg/s arrived, and so in 3 of 4 steps. "
            "It pumps the loop, so another member changed the flow on its way back"
        )

    def test_a_simulated_member_with_a_flow_of_its_own_is_refused_together_with_its_balance(self, tmp_path: Path) -> None:
        """Catches loops not found in the records of a run, and other faults of the run hidden behind the mass fault."""
        with pytest.raises(EnergyBalanceError) as raised:
            LoopConservationRig.simulator(tmp_path, boiler_flow_in_kg_per_second=0.359).run_all_timesteps()

        assert [(fault.code, fault.component) for fault in raised.value.faults] == [("AR-04", "boiler"), ("AR-12", "boiler"), ("AR-12", "hds")]

    @pytest.mark.parametrize(("boiler_flow_in_kg_per_second", "faults"), [(0.2701, 0), (0.2699, 0), (0.2701001, 2), (0.2698999, 2)])
    def test_the_tolerance_is_the_convergence_criterion(self, boiler_flow_in_kg_per_second: float, faults: int) -> None:
        """Catches a tolerance other than 1e-4 kg/s, and a difference of exactly that refused for its rounding in one direction."""
        subject = LoopConservationRig.subject(
            hds_flows=[0.0, 0.27], boiler_flows=[0.0, boiler_flow_in_kg_per_second], hds_returns=[45.0, 45.0], boiler_supplies=[45.0, 55.0],
        )

        assert len(FluidLoopMassConserved().check(subject)) == faults

    @pytest.mark.parametrize(
        ("pipe_flow_in_kg_per_second", "boiler_flow_in_kg_per_second", "places"),
        [
            (0.2701, 0.2702, []),
            (0.2701, 0.27021, [("AR-12", "hds", "FlowOut"), ("AR-12", "boiler", "FlowOut")]),
            (0.27015, 0.27015, [("AR-12", "pipe", "FlowOut")]),
        ],
    )
    def test_the_pump_owner_is_allowed_the_last_change_of_every_other_member(
        self, pipe_flow_in_kg_per_second: float, boiler_flow_in_kg_per_second: float, places: List[Any]
    ) -> None:
        """Catches a converged loop of three refused, whose flow comes back two passes old, and a pass-through allowed as much."""
        subject = LoopConservationRig.subject(
            hds_flows=[0.27], boiler_flows=[boiler_flow_in_kg_per_second], hds_returns=[45.0], boiler_supplies=[55.0],
            with_pipe=True, pipe_flows=[pipe_flow_in_kg_per_second],
        )

        assert codes_and_places(FluidLoopMassConserved().check(subject)) == places

    def test_a_third_member_that_changes_the_flow_is_named_and_the_one_behind_it_is_not(self) -> None:
        """Catches a check of the pump owner alone: the pipe sends on 0.35 of 0.27 kg/s, and the boiler passes the 0.35 on."""
        subject = LoopConservationRig.subject(
            hds_flows=[0.27], boiler_flows=[0.35], hds_returns=[45.0], boiler_supplies=[55.0], with_pipe=True, pipe_flows=[0.35],
        )

        faults = FluidLoopMassConserved().check(subject)

        assert codes_and_places(faults) == [("AR-12", "hds", "FlowOut"), ("AR-12", "pipe", "FlowOut")]
        assert all("Loop 'hds.distribution' (hds.distribution, pipe.series, boiler.space_heating)" in fault.message for fault in faults)

    @pytest.mark.parametrize("flow", [math.nan, math.inf])
    def test_a_flow_that_is_no_number_is_a_fault(self, flow: float) -> None:
        """Catches a flow whose output allows NaN, which ``AR-01`` passes, taken as conserved: no comparison with NaN holds."""
        subject = LoopConservationRig.subject(
            hds_flows=[0.27, 0.27], boiler_flows=[0.27, flow], hds_returns=[45.0, 45.0], boiler_supplies=[55.0, 55.0], flow_may_be_non_finite=True,
        )

        assert not Finite().check(subject)
        assert codes_and_places(FluidLoopMassConserved().check(subject)) == [("AR-12", "hds", "FlowOut"), ("AR-12", "boiler", "FlowOut")]

    def test_a_table_with_nan_is_refused_alone(self) -> None:
        """Catches the loop rules reading a table ``AR-01`` refuses, which would change the error a caller catches."""
        subject = LoopConservationRig.subject(
            hds_flows=[0.27], boiler_flows=[0.359], hds_returns=[45.0], boiler_supplies=[55.0], boiler_booked_in_watt=[math.nan],
        )

        findings = SetupRuleRegistry.collect().findings(RuleStage.AFTER_RUN, subject, SetupKind.DEMO)

        assert findings.violation_type is NonFiniteResultsError
        assert {Skip("AR-12", ("AR-01",)), Skip("AR-13", ("AR-01",))} <= set(findings.skipped)


class TestFluidLoopMemberRule:
    """What the rules about the members of a loop share: a run they cannot read is a fault, and the heat a fluid carries."""

    def test_a_loop_without_one_pump_owner_is_a_fault_of_every_rule(self) -> None:
        """Catches a rule that raises, which would hide the faults of all other rules of the run."""
        run = LoopConservationRig.subject(hds_flows=[0.27], boiler_flows=[0.27], hds_returns=[45.0], boiler_supplies=[55.0])
        subject = RunResults(run.results, run.outputs, Member.generator_and_tank(generator_pumps=False), run.timesteps, run.read_energy_balance)

        for rule in (HeatingOnlyLoopNeverCools(), FluidLoopMassConserved(), FluidLoopEnergyConserved()):
            (fault,) = rule.check(subject)
            assert "The fluid loops of the run cannot be checked: the loop (Boiler.space_heating, Tank.generator) has 0 pumping port sets" in fault.message

    def test_a_channel_without_a_column_is_a_fault_at_its_member_and_the_others_are_judged(self) -> None:
        """Catches a missing column that ends as a bare key error, or that hides the fault at another member."""
        run = LoopConservationRig.subject(
            hds_flows=[0.27], boiler_flows=[0.35], hds_returns=[45.0], boiler_supplies=[55.0], with_pipe=True, pipe_flows=[0.35],
        )
        kept = [column for column, output in enumerate(run.outputs) if (output.component_name, output.field_name) != ("hds", "FlowOut")]
        subject = RunResults(run.results.iloc[:, kept], tuple(run.outputs[column] for column in kept), run.components, run.timesteps, run.read_energy_balance)

        faults = FluidLoopMassConserved().check(subject)

        assert [fault.component for fault in faults] == ["hds", "pipe"]
        assert "the flow_out of hds.distribution is hds.FlowOut, an output the run does not have" in faults[0].message
        assert "the flow_in of pipe.series is hds.FlowOut, an output the run does not have" in faults[1].message

    def test_an_input_that_is_not_connected_has_no_column(self) -> None:
        """Catches a member whose input reads nothing judged by the column of another."""
        run = LoopConservationRig.subject(hds_flows=[0.27], boiler_flows=[0.27], hds_returns=[45.0], boiler_supplies=[55.0])
        subject = RunResults(run.results, run.outputs, (Member.of("Boiler", loop_name="dhw", supplies=True, pumps=True),), 1, run.read_energy_balance)

        with pytest.raises(FluidLoopError, match="the flow_in of Boiler.dhw is an input that is not connected"):
            subject.loop_column(subject.fluid_loop_walk.port_sets[0], LoopQuantity.FLOW_IN)

    def test_the_heat_a_member_carries_has_one_sign_at_both_ends(self) -> None:
        """Catches the temperatures of a receiver taken like a supplier's."""
        subject = LoopConservationRig.subject(hds_flows=[0.27] * 2, boiler_flows=[0.27] * 2, hds_returns=[45.0, 55.0], boiler_supplies=[55.0, 45.0])

        for member in subject.fluid_loops[0].port_sets:
            assert FluidLoopMassConserved.carried_heat_in_watt(subject, member).tolist() == pytest.approx([11286.0, -11286.0], rel=1e-12)

    def test_a_step_is_named_with_its_time(self) -> None:
        """Catches a step named by its number alone, or with the time of another step."""
        subject = LoopConservationRig.subject(hds_flows=[0.27] * 2, boiler_flows=[0.27] * 2, hds_returns=[45.0] * 2, boiler_supplies=[55.0] * 2)

        assert FluidLoopMassConserved.step_label(subject, 1) == "step 1 (2021-01-01T00:15:00)"


class TestFluidLoopEnergyConserved:
    """``AR-13``: the heat a member tags as booked is the heat its fluid carries, within the largest of 1 W, 0.1 % and 1e-4 K."""

    #: The heat 0.27 kg/s of water carry over 10 K, in W.
    CARRIED_IN_WATT: ClassVar[float] = 11286.0

    @classmethod
    def heating(cls, *, boiler_books_in_watt: float, hds_books_in_watt: float) -> RunResults:
        """Return a run of two steps in which the loop stands still, then carries 11,286 W; the members book right in the first."""
        return LoopConservationRig.subject(
            hds_flows=[0.0, 0.27], boiler_flows=[0.0, 0.27], hds_returns=[50.0, 50.0], boiler_supplies=[50.0, 60.0],
            boiler_booked_in_watt=[0.0, boiler_books_in_watt], hds_booked_in_watt=[0.0, hds_books_in_watt],
        )

    def test_a_wrong_booking_is_logged_and_does_not_refuse_the_run(self) -> None:
        """Catches the rule refusing runs before the components tag what they book, or its fault without the numbers to look for."""
        subject = self.heating(boiler_books_in_watt=15006.2, hds_books_in_watt=self.CARRIED_IN_WATT)

        findings = SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, subject, SetupKind.DEMO)

        assert codes_and_places(findings.logged) == [("AR-13", "boiler", "ThermalOutputPowerSh")]
        assert findings.logged[0].message.startswith(
            "Loop 'hds.distribution' (hds.distribution, boiler.space_heating): member 'boiler' booked 15006.2 W in step 1 "
            "(2021-01-01T00:15:00) where its fluid carried 11286 W, and so in 1 of 2 steps. A member books the heat of the flow and the "
            "temperatures it publishes"
        )

    def test_the_heat_a_simulated_member_tags_is_read_from_the_record_of_the_run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Catches the booked heat lost on the way into the run's record, which would leave every real run unchecked."""
        monkeypatch.setattr(FluidLoopEnergyConserved, "ENFORCED", True)

        with pytest.raises(FluidLoopConservationError) as raised:
            LoopConservationRig.simulator(tmp_path, boiler_flow_in_kg_per_second=0.27, boiler_books_in_watt=15006.2).run_all_timesteps()

        assert codes_and_places(raised.value.faults) == [("AR-13", "boiler", "BookedHeat")]

    @pytest.mark.parametrize("fluid", list(LoopFluid))
    def test_both_members_book_a_positive_heat_while_heating_and_a_negative_one_while_cooling(self, fluid: LoopFluid) -> None:
        """Catches a wrong sign at the receiver or while cooling, and water's specific heat used for brine."""
        carried_in_watt = [0.5 * fluid.specific_heat_j_per_kg_k * difference_in_kelvin for difference_in_kelvin in (3.0, -2.0)]
        subject = LoopConservationRig.subject(
            hds_flows=[0.5, 0.5], boiler_flows=[0.5, 0.5], hds_returns=[10.0, 12.0], boiler_supplies=[13.0, 10.0], fluid=fluid,
            boiler_booked_in_watt=carried_in_watt, hds_booked_in_watt=carried_in_watt,
        )

        assert not FluidLoopEnergyConserved().check(subject)

    def test_a_receiver_that_books_a_wrong_heat_is_named(self) -> None:
        """Catches a check of the supplier alone."""
        subject = self.heating(boiler_books_in_watt=self.CARRIED_IN_WATT, hds_books_in_watt=-self.CARRIED_IN_WATT)

        assert codes_and_places(FluidLoopEnergyConserved().check(subject)) == [("AR-13", "hds", "ThermalPowerDelivered")]

    @pytest.mark.parametrize(
        ("flow_in_kg_per_second", "difference_in_kelvin", "error_in_watt", "faults"),
        [
            (0.0, 10.0, 1.0, 0),
            (0.0, 10.0, -1.001, 1),
            (0.27, 10.0, 11.286, 0),
            (0.27, 10.0, -11.287, 1),
            # 10 kg/s over 1e-4 K are 4.18 W, more than the 1 W and than 0.1 % of nothing
            (10.0, 0.0, 4.18, 0),
            (10.0, 0.0, 4.181, 1),
            (0.27, 10.0, math.nan, 1),
        ],
    )
    def test_the_tolerance_is_the_largest_of_one_watt_a_thousandth_and_the_last_change_of_the_temperature(
        self, flow_in_kg_per_second: float, difference_in_kelvin: float, error_in_watt: float, faults: int
    ) -> None:
        """Catches another tolerance, one of exactly that much refused, and NaN taken as within it."""
        carried_in_watt = flow_in_kg_per_second * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * difference_in_kelvin
        subject = LoopConservationRig.subject(
            hds_flows=[flow_in_kg_per_second], boiler_flows=[flow_in_kg_per_second], hds_returns=[50.0], boiler_supplies=[50.0 + difference_in_kelvin],
            boiler_booked_in_watt=[carried_in_watt + error_in_watt],
        )

        assert len(FluidLoopEnergyConserved().check(subject)) == faults

    @pytest.mark.parametrize(("booked_in_watt", "supply_temperature_in_celsius"), [(0.0, math.inf), (math.inf, 60.0), (math.inf, math.inf)])
    def test_an_infinite_heat_is_a_fault(self, booked_in_watt: float, supply_temperature_in_celsius: float) -> None:
        """Catches any booked heat passed where the carried one is infinite, since 0.1 % of that is infinite too."""
        subject = LoopConservationRig.subject(
            hds_flows=[0.27], boiler_flows=[0.27], hds_returns=[50.0], boiler_supplies=[supply_temperature_in_celsius],
            boiler_booked_in_watt=[booked_in_watt],
        )

        assert codes_and_places(FluidLoopEnergyConserved().check(subject)) == [("AR-13", "boiler", "ThermalOutputPowerSh")]


class TestTheFamily:
    """What the rules of the balance share: the error they raise and the one balance they read."""

    @staticmethod
    def linked_vessel() -> EnergyBalanceReport:
        """A vessel that closes and whose heat comes from and goes to the boundary "heat loss to outdoors", so every port has a peer."""
        outdoors = lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS
        heat_in, heat_out, loss, stored = vessel(4000.0, 700.0, 200.0, 250.0)
        return report(
            [
                (*heat_in[:3], EnergyPort(CONSUMPTION, SH, environment=outdoors), heat_in[4]),
                (*heat_out[:3], EnergyPort(PRODUCTION, SH, environment=outdoors), heat_out[4]),
                loss,
                stored,
            ]
        )

    def test_the_balance_rules_raise_energy_balance_error(self) -> None:
        """Catches an ``except EnergyBalanceError`` (the assembly harness has one) that a balance fault would slip past."""
        balance_rules = (
            ColumnsReadable, NoPortOnANode, PortFinite, ComponentBalanceCloses, LinkCloses, LoopFaults, PortLinked, ComponentDeclared,
        )
        conservation_rules = (HeatingOnlyLoopNeverCools, FluidLoopMassConserved, FluidLoopEnergyConserved)
        assert all(rule.VIOLATION is EnergyBalanceError for rule in balance_rules)
        assert all(rule.VIOLATION is FluidLoopConservationError for rule in conservation_rules)
        assert issubclass(FluidLoopConservationError, EnergyBalanceError)
        assert issubclass(EnergyBalanceError, ValueError) and EnergyBalanceRule.VIOLATION is EnergyBalanceError

    def test_the_subject_reads_the_balance_once(self) -> None:
        """Catches a balance computed again by every rule that reads it, which costs a year's table each time."""
        reads: List[int] = []
        balance = self.linked_vessel()

        def read() -> EnergyBalanceReport:
            """Counts the reads."""
            reads.append(1)
            return balance

        subject = RunResults(results=pd.DataFrame(), outputs=(), components=(), timesteps=0, read_energy_balance=read)
        SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, subject, SetupKind.RESIDENTIAL)

        assert subject.energy_balance is balance and len(reads) == 1

    def test_a_finite_table_and_a_closing_balance_pass_every_rule(self) -> None:
        """Catches a rule that refuses a run whose results and balance hold."""
        balance = self.linked_vessel()
        subject = RunResults(
            results=pd.DataFrame(np.ones((1, 1)), index=pd.date_range("2021-01-01", periods=1, freq="900s")),
            outputs=tuple(Table.outputs(1)), components=(), timesteps=1, read_energy_balance=lambda: balance,
        )

        findings = SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, subject, SetupKind.RESIDENTIAL)

        assert not findings.faults and not findings.skipped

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
from hisim.contracts.energy_ports import EnergyPort, FluidLoop, LoopFluid, MeteredExchange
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
    EnergyMismatch,
    Finite,
    FluidLoopConservationError,
    FluidLoopEnergyConserved,
    FluidLoopMassConserved,
    HeatingOnlyLoopNeverCools,
    LinkCloses,
    LoopFaults,
    MassMismatch,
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
    """``AR-11``: no supplier of a loop that may not cool removes heat from its water beyond the noise."""

    @staticmethod
    def boiler_cooling_the_tank(return_temperature_in_celsius: float, may_cool: bool) -> EnergyBalanceReport:
        """The rig's boiler and tank, the tank's return at ``return_temperature_in_celsius`` against the 60 °C supply."""
        return LoopRig.cooling(return_temperature_in_celsius, may_cool=may_cool)

    def test_a_heating_only_loop_that_cools_is_a_fault_at_the_supplier_s_flow(self) -> None:
        """Catches cooling booked on a loop whose members do not all allow it, as the hot-water loop showed (hisim-false-cooling-edge-7130)."""
        (fault,) = HeatingOnlyLoopNeverCools().check(fft.AfterRunRules.subject(self.boiler_cooling_the_tank(70.0, may_cool=False)))

        assert codes_and_places([fault]) == [("AR-11", "Boiler", "Flow")]
        assert fault.message.startswith(
            "the loop Boiler.space_heating heats only (Boiler.space_heating, Tank.space_heating say may_cool=False), and its "
            "supplier Boiler removed heat from the water in 1 steps, first in step 0 (2021-01-01T00:00:00), up to 4,180 W"
        )

    def test_a_loop_that_may_cool_or_noise_below_one_watt_is_no_fault(self) -> None:
        """Catches a refused cooling loop, or convergence noise refused as cooling."""
        assert not HeatingOnlyLoopNeverCools().check(fft.AfterRunRules.subject(self.boiler_cooling_the_tank(70.0, may_cool=True)))
        # 0.1 kg/s over 2e-3 K is 0.836 W: noise
        assert not HeatingOnlyLoopNeverCools().check(fft.AfterRunRules.subject(self.boiler_cooling_the_tank(60.002, may_cool=False)))

    def test_its_faults_raise_fluid_loop_conservation_error_and_energy_balance_error(self) -> None:
        """Catches a heating-only loop that cooled passing the run or missing either exception type."""
        with pytest.raises(FluidLoopConservationError, match="AR-11") as raised:
            fft.AfterRunRules.refuse(self.boiler_cooling_the_tank(70.0, may_cool=False))
        assert isinstance(raised.value, EnergyBalanceError)
        assert HeatingOnlyLoopNeverCools.ENFORCED and HeatingOnlyLoopNeverCools.REQUIRES == frozenset({"AR-03"})

    def test_boiler_colder_supply_raises_with_pump_owner_loop_id_and_heat_pump_with_may_cool_passes(self) -> None:
        """Catches a boiler cooling an HDS-pumped loop missing the pump owner's loop id, or a cooling heat pump failing."""
        def run_pair(*, boiler_may_cool: bool, hds_may_cool: bool) -> EnergyBalanceReport:
            hds_loop = FluidLoop(
                "distribution", carrier=SH, fluid=LoopFluid.WATER, supplies=False, may_cool=hds_may_cool, pumps=True
            )
            boiler_loop = FluidLoop(
                "space_heating", carrier=SH, fluid=LoopFluid.WATER, supplies=True, may_cool=boiler_may_cool, pumps=False
            )
            hds = Member.tag(Member.component("hds"), hds_loop)
            boiler = Member.tag(Member.component("boiler"), boiler_loop)
            Member.link(hds, boiler)
            Member.link(boiler, hds)
            heat_in_watt = 0.27 * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * (45.0 - 55.0)
            boiler.add_output(
                "boiler", "HeatIn", lt.LoadTypes.HEATING, lt.Units.WATT, output_description="heat",
                energy_port=EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT),
            )
            hds.add_output(
                "hds", "Loss", lt.LoadTypes.HEATING, lt.Units.WATT, output_description="loss",
                energy_port=EnergyPort(lt.EnergyRole.LOSS, SH),
            )
            outputs = [*hds.outputs, *boiler.outputs]
            row = [0.27, 55.0, heat_in_watt, 0.27, 45.0, heat_in_watt]
            table = pd.DataFrame([row], index=pd.date_range("2021-01-01", periods=1, freq="900s"))
            return EnergyBalanceReport(table, outputs, [hds, boiler], 900)

        with pytest.raises(FluidLoopConservationError) as raised:
            fft.AfterRunRules.refuse(run_pair(boiler_may_cool=False, hds_may_cool=False))
        (fault,) = raised.value.faults
        assert (fault.code, fault.component) == ("AR-11", "boiler")
        assert "the loop hds.distribution heats only" in fault.message
        assert "supplier boiler removed heat from the water in 1 steps, first in step 0 (2021-01-01T00:00:00), up to 11,286 W" in fault.message

        # A heat pump that may cool wired to an HDS that forbids cooling is still a heating-only loop.
        with pytest.raises(FluidLoopConservationError, match=r"hds\.distribution say|hds\.distribution says"):
            fft.AfterRunRules.refuse(run_pair(boiler_may_cool=True, hds_may_cool=False))

        # A heat pump with may_cool=True on every member passes the exact same colder-supply step.
        fft.AfterRunRules.refuse(run_pair(boiler_may_cool=True, hds_may_cool=True))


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
        # Close each component's energy balance with its own booked flow (simulating pre-#1117 boiler burning fuel for 0.359 kg/s).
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


class LoopConservationRig:
    """Builds hand-built ``RunResults`` for closed fluid loops to test ``AR-12`` and ``AR-13`` directly."""

    @staticmethod
    def two_member_subject(
        *,
        hds_flows: Sequence[float],
        boiler_flows: Sequence[float],
        hds_returns: Sequence[float],
        boiler_supplies: Sequence[float],
        boiler_booked_in_watt: Optional[Sequence[float]] = None,
        hds_booked_in_watt: Optional[Sequence[float]] = None,
        boiler_booked_output: Optional[str] = None,
        hds_booked_output: Optional[str] = None,
        boiler_booked_unit: lt.Units = lt.Units.WATT,
        fluid: LoopFluid = LoopFluid.WATER,
        may_cool: bool = False,
    ) -> RunResults:
        """Build an HDS-pumped ``hds.distribution`` / ``boiler.space_heating`` loop with optional booked-heat columns."""
        hds_loop = FluidLoop(
            "distribution", carrier=SH, fluid=fluid, supplies=False, may_cool=may_cool, pumps=True,
            booked_heat_output=hds_booked_output,
        )
        boiler_loop = FluidLoop(
            "space_heating", carrier=SH, fluid=fluid, supplies=True, may_cool=may_cool, pumps=False,
            booked_heat_output=boiler_booked_output,
        )
        hds = Member.tag(Member.component("hds"), hds_loop)
        boiler = Member.tag(Member.component("boiler"), boiler_loop)
        Member.link(hds, boiler)
        Member.link(boiler, hds)

        data: Dict[str, Sequence[float]] = {
            "hds.FlowOut": hds_flows,
            "hds.TemperatureOut": hds_returns,
            "boiler.FlowOut": boiler_flows,
            "boiler.TemperatureOut": boiler_supplies,
        }
        specific_heat = fluid.specific_heat_j_per_kg_k
        loop_heat_in_watt = [
            flow * specific_heat * (t_sup - t_ret)
            for flow, t_sup, t_ret in zip(hds_flows, boiler_supplies, hds_returns, strict=True)
        ]
        boiler.add_output(
            "boiler", "HeatIn", lt.LoadTypes.HEATING, lt.Units.WATT, output_description="heat in",
            energy_port=EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT),
        )
        hds.add_output(
            "hds", "HeatLoss", lt.LoadTypes.HEATING, lt.Units.WATT, output_description="heat loss",
            energy_port=EnergyPort(lt.EnergyRole.LOSS, SH),
        )
        data["boiler.HeatIn"] = loop_heat_in_watt
        data["hds.HeatLoss"] = loop_heat_in_watt
        if boiler_booked_in_watt is not None:
            name = boiler_booked_output or "ThermalOutputPowerSh"
            boiler.add_output("boiler", name, lt.LoadTypes.HEATING, boiler_booked_unit, output_description="booked heat")
            data[f"boiler.{name}"] = boiler_booked_in_watt
        if hds_booked_in_watt is not None:
            name = hds_booked_output or "ThermalPowerDelivered"
            hds.add_output("hds", name, lt.LoadTypes.HEATING, lt.Units.WATT, output_description="delivered heat")
            data[f"hds.{name}"] = hds_booked_in_watt

        outputs = (*hds.outputs, *boiler.outputs)
        steps = len(hds_flows)
        index = pd.date_range("2021-01-01", periods=steps, freq="900s")
        columns = [data[f"{output.component_name}.{output.field_name}"] for output in outputs]
        table = pd.DataFrame({f"c{i}": col for i, col in enumerate(columns)}, index=index)
        return RunResults(
            results=table,
            outputs=outputs,
            components=(hds, boiler),
            timesteps=steps,
            read_energy_balance=lambda: EnergyBalanceReport(table, outputs, (hds, boiler), 900),
        )


class TestFluidLoopMassConserved:
    """``AR-12``: at every member of every closed fluid loop, ``flow_out == flow_in`` within 1e-4 kg/s."""

    def test_pre_1117_gas_boiler_mismatch_raises_fluid_loop_conservation_error(self) -> None:
        """Catches a pass-through boiler inventing its own 0.359 kg/s flow on a loop where HDS pumps 0.27 kg/s."""
        subject = LoopConservationRig.two_member_subject(
            hds_flows=[0.27, 0.27, 0.27, 0.27],
            boiler_flows=[0.27, 0.359, 0.359, 0.359],
            hds_returns=[45.0, 45.0, 45.0, 45.0],
            boiler_supplies=[55.0, 55.0, 55.0, 55.0],
        )

        faults = FluidLoopMassConserved().check(subject)

        assert codes_and_places(faults) == [("AR-12", "hds", "FlowOut"), ("AR-12", "boiler", "FlowOut")]
        boiler_fault = next(fault for fault in faults if fault.component == "boiler")
        assert "Loop 'hds.distribution' (hds.distribution, boiler.space_heating)" in boiler_fault.message
        assert "member 'boiler' sent 0.359 kg/s in step 1 (2021-01-01T00:15:00) where 0.27 kg/s arrived" in boiler_fault.message
        assert "in 3 of 4 steps" in boiler_fault.message

        with pytest.raises(FluidLoopConservationError) as raised:
            SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, subject, SetupKind.DEMO)
        assert isinstance(raised.value, EnergyBalanceError)
        assert [fault.code for fault in raised.value.faults] == ["AR-12", "AR-12"]

    def test_pre_1117_mismatch_raises_end_to_end_through_simulator_run_record(self, tmp_path: Path) -> None:
        """Catches ``AR-12`` failing to read frozen ``ComponentRunRecord`` port sets after a real ``Simulator`` run."""
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        parameters.result_directory = str(tmp_path / "results_mass_mismatch")
        simulator = Simulator(str(tmp_path), "mass_mismatch", parameters)
        simulator.declare_setup_kind(SetupKind.DEMO)
        hds = _LoopFixtureComponent(
            parameters,
            _LoopFixtureConfig(
                component_id=ComponentID("hds"),
                loop_name="distribution",
                pumps=True,
                supplies=False,
                published_flow_in_kg_per_second=0.27,
                published_temperature_in_celsius=45.0,
            ),
        )
        boiler = _LoopFixtureComponent(
            parameters,
            _LoopFixtureConfig(
                component_id=ComponentID("boiler"),
                loop_name="space_heating",
                pumps=False,
                supplies=True,
                published_flow_in_kg_per_second=0.359,
                published_temperature_in_celsius=55.0,
            ),
        )
        boiler.connect_input("FlowIn", "hds", "FlowOut")
        boiler.connect_input("TemperatureIn", "hds", "TemperatureOut")
        hds.connect_input("FlowIn", "boiler", "FlowOut")
        hds.connect_input("TemperatureIn", "boiler", "TemperatureOut")
        simulator.add_component(hds)
        simulator.add_component(boiler)

        with pytest.raises(FluidLoopConservationError) as raised:
            simulator.run_all_timesteps()
        assert isinstance(raised.value, EnergyBalanceError)
        assert any(
            fault.code == "AR-12"
            and fault.component == "boiler"
            and "Loop 'hds.distribution'" in fault.message
            and "0.359 kg/s" in fault.message
            and "0.27 kg/s" in fault.message
            for fault in raised.value.faults
        )

    def test_matching_flows_and_within_tolerance_pass(self) -> None:
        """Catches false positives on conserved flows or differences within the 1e-4 kg/s convergence tolerance."""
        subject = LoopConservationRig.two_member_subject(
            hds_flows=[0.27, 0.27, 0.0],
            boiler_flows=[0.27, 0.27009, 0.0],
            hds_returns=[45.0, 45.0, 45.0],
            boiler_supplies=[55.0, 55.0, 45.0],
        )

        assert not FluidLoopMassConserved().check(subject)

    def test_three_member_loop_identifies_the_member_that_altered_the_flow(self) -> None:
        """Catches a check that only inspects the pump owner instead of every member on a multi-member loop."""
        hds = Member.of("HDS", loop_name="distribution", supplies=False, pumps=True)
        buffer = Member.of("Buffer", loop_name="series", supplies=False, pumps=False)
        boiler = Member.of("Boiler", loop_name="space_heating", supplies=True, pumps=False)
        Member.link(hds, buffer)
        Member.link(buffer, boiler)
        Member.link(boiler, hds)
        outputs = (*hds.outputs, *buffer.outputs, *boiler.outputs)
        # HDS pumps 0.27 -> Buffer changes it to 0.35 -> Boiler faithfully passes 0.35 back to HDS.
        row = [0.27, 45.0, 0.35, 48.0, 0.35, 55.0]
        table = pd.DataFrame([row], index=pd.date_range("2021-01-01", periods=1, freq="900s"))
        subject = RunResults(results=table, outputs=outputs, components=(hds, buffer, boiler), timesteps=1, read_energy_balance=Table.no_balance)

        faults = FluidLoopMassConserved().check(subject)

        assert codes_and_places(faults) == [("AR-12", "HDS", "FlowOut"), ("AR-12", "Buffer", "FlowOut")]

    def test_find_mismatch_and_describe(self) -> None:
        """Catches boundary errors in the pure static helper and formatting regressions in ``MassMismatch.describe``."""
        assert (
            FluidLoopMassConserved.find_mismatch(
                flow_in_in_kg_per_second=np.array([0.27, 0.27]),
                flow_out_in_kg_per_second=np.array([0.27, 0.27 + 1e-4]),
            )
            is None
        )
        mismatch = FluidLoopMassConserved.find_mismatch(
            flow_in_in_kg_per_second=np.array([0.27, 0.27, 0.27]),
            flow_out_in_kg_per_second=np.array([0.27, 0.359, 0.359]),
        )
        assert mismatch == MassMismatch(
            first_step=1, failing_steps=2, total_steps=3, sent_in_kg_per_second=0.359, arrived_in_kg_per_second=0.27
        )
        assert mismatch.describe(
            loop_id="hds.distribution",
            members=("hds.distribution", "boiler.space_heating"),
            member="boiler",
            first_time="2021-01-01T00:15:00",
        ) == (
            "Loop 'hds.distribution' (hds.distribution, boiler.space_heating): member 'boiler' sent 0.359 kg/s in "
            "step 1 (2021-01-01T00:15:00) where 0.27 kg/s arrived, and so in 2 of 3 steps. Every member but the pump "
            "owner passes the flow through unchanged"
        )


class TestFluidLoopEnergyConserved:
    """``AR-13``: every loop member declaring ``booked_heat_output`` books ``m c dT`` within ``max(1 W, 0.1 %)`` (switched off)."""

    def test_switched_off_by_default_logs_without_raising_and_fails_when_enabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Catches AR-13 either raising while switched off or failing to raise ``FluidLoopConservationError`` when switched on."""
        assert FluidLoopEnergyConserved.ENFORCED is False
        assert FluidLoopEnergyConserved.VIOLATION is FluidLoopConservationError
        carried = 0.27 * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * 10.0  # 11,286 W
        wrong_booked = 0.359 * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * 10.0  # 15,006.2 W
        subject = LoopConservationRig.two_member_subject(
            hds_flows=[0.27, 0.27],
            boiler_flows=[0.27, 0.27],
            hds_returns=[50.0, 50.0],
            boiler_supplies=[60.0, 60.0],
            boiler_booked_in_watt=[carried, wrong_booked],
            boiler_booked_output="ThermalOutputPowerSh",
        )

        # Direct invocation finds the mismatch with loop id, member, step, count, and values.
        (fault,) = FluidLoopEnergyConserved().check(subject)
        assert (fault.code, fault.component, fault.port) == ("AR-13", "boiler", "ThermalOutputPowerSh")
        assert "Loop 'hds.distribution' (hds.distribution, boiler.space_heating)" in fault.message
        assert "member 'boiler' booked 15006.2 W on 'ThermalOutputPowerSh' in step 1 (2021-01-01T00:15:00)" in fault.message
        assert "carried 11286 W, and so in 1 of 2 steps" in fault.message

        # Switched off (default): registry logs AR-13 and does not raise.
        findings = SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, subject, SetupKind.DEMO)
        assert not findings.faults and [logged.code for logged in findings.logged] == ["AR-13"]

        # Switched on: registry raises FluidLoopConservationError (which is also an EnergyBalanceError).
        monkeypatch.setattr(FluidLoopEnergyConserved, "ENFORCED", True)
        with pytest.raises(FluidLoopConservationError) as raised:
            SetupRuleRegistry.collect().run(RuleStage.AFTER_RUN, subject, SetupKind.DEMO)
        assert isinstance(raised.value, EnergyBalanceError)
        assert [item.code for item in raised.value.faults] == ["AR-13"]

    def test_matching_supplier_and_receiver_including_cooling_kw_and_brine_pass(self) -> None:
        """Catches sign bugs on receivers or cooling steps, kW conversion bugs, or hardcoded water specific heat."""
        c_brine = LoopFluid.BRINE.specific_heat_j_per_kg_k
        heating_w = 0.5 * c_brine * 3.0
        cooling_w = 0.5 * c_brine * (-2.0)
        subject = LoopConservationRig.two_member_subject(
            hds_flows=[0.5, 0.5],
            boiler_flows=[0.5, 0.5],
            hds_returns=[10.0, 12.0],
            boiler_supplies=[13.0, 10.0],
            boiler_booked_in_watt=[heating_w / 1000.0, cooling_w / 1000.0],
            hds_booked_in_watt=[heating_w, cooling_w],
            boiler_booked_output="ThermalOutputPowerKw",
            hds_booked_output="ThermalPowerDelivered",
            boiler_booked_unit=lt.Units.KILOWATT,
            fluid=LoopFluid.BRINE,
            may_cool=True,
        )

        assert not FluidLoopEnergyConserved().check(subject)

    def test_missing_or_wrong_unit_booked_heat_output_reports_fault_without_raising(self) -> None:
        """Catches AR-13 raising inside ``check`` when a member names a missing or non-power booked-heat output."""
        missing_subject = LoopConservationRig.two_member_subject(
            hds_flows=[0.27],
            boiler_flows=[0.27],
            hds_returns=[50.0],
            boiler_supplies=[60.0],
            boiler_booked_output="NoSuchOutput",
        )
        (missing_fault,) = FluidLoopEnergyConserved().check(missing_subject)
        assert (missing_fault.code, missing_fault.component, missing_fault.port) == ("AR-13", "boiler", "NoSuchOutput")
        assert "which the run does not publish" in missing_fault.message

        bad_unit_subject = LoopConservationRig.two_member_subject(
            hds_flows=[0.27],
            boiler_flows=[0.27],
            hds_returns=[50.0],
            boiler_supplies=[60.0],
            boiler_booked_in_watt=[11286.0],
            boiler_booked_output="ThermalOutputPowerSh",
            boiler_booked_unit=lt.Units.CELSIUS,
        )
        (unit_fault,) = FluidLoopEnergyConserved().check(bad_unit_subject)
        assert "expected W or kW" in unit_fault.message

    def test_carried_heat_find_mismatch_and_describe(self) -> None:
        """Catches tolerance-edge bugs in ``find_mismatch``, sign errors in ``carried_heat_in_watt``, and formatting regressions."""
        carried_supplier = FluidLoopEnergyConserved.carried_heat_in_watt(
            mass_flow_in_kg_per_second=np.array([0.27, 0.27]),
            temperature_out_in_celsius=np.array([60.0, 45.0]),
            temperature_in_in_celsius=np.array([50.0, 55.0]),
            specific_heat_in_joule_per_kg_kelvin=hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K,
            supplies=True,
        )
        carried_receiver = FluidLoopEnergyConserved.carried_heat_in_watt(
            mass_flow_in_kg_per_second=np.array([0.27, 0.27]),
            temperature_out_in_celsius=np.array([50.0, 55.0]),
            temperature_in_in_celsius=np.array([60.0, 45.0]),
            specific_heat_in_joule_per_kg_kelvin=hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K,
            supplies=False,
        )
        assert carried_supplier.tolist() == pytest.approx([11286.0, -11286.0], rel=1e-12)
        assert carried_receiver.tolist() == pytest.approx([11286.0, -11286.0], rel=1e-12)

        # Within max(1 W, 0.1 %): 0.99 W on 0 W and 9.9 W on 10,000 W pass.
        assert (
            FluidLoopEnergyConserved.find_mismatch(
                booked_in_watt=np.array([0.99, 10009.9]),
                carried_in_watt=np.array([0.0, 10000.0]),
            )
            is None
        )
        mismatch = FluidLoopEnergyConserved.find_mismatch(
            booked_in_watt=np.array([0.0, 10010.5]),
            carried_in_watt=np.array([0.0, 10000.0]),
        )
        assert mismatch == EnergyMismatch(
            first_step=1, failing_steps=1, total_steps=2, booked_in_watt=10010.5, carried_in_watt=10000.0
        )
        assert mismatch.describe(
            loop_id="hds.distribution",
            members=("hds.distribution", "boiler.space_heating"),
            member="boiler",
            channel="ThermalOutputPowerSh",
            first_time="2021-01-01T00:15:00",
        ) == (
            "Loop 'hds.distribution' (hds.distribution, boiler.space_heating): member 'boiler' booked 10010.5 W on "
            "'ThermalOutputPowerSh' in step 1 (2021-01-01T00:15:00) where its fluid carried 10000 W, and so in 1 of 2 "
            "steps. Every member books the heat its own published flow and temperatures carry"
        )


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

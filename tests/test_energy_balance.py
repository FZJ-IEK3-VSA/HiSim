"""The energy-balance check and the Sankey graph, on synthetic components (hisim-energy-sankeys-9uoo.1, .2, .9, .18).

Each test builds a result table by hand: a few outputs that declare energy ports, the columns they fill, and
stand-ins for the wrapped components carrying their wiring. The numbers are chosen so the expected residual,
throughput and verdict can be read off the test. The graph tests follow ``roadmap/complete_energy_sankeys_spec.md``
§4 and owner decision Q-J: controllers are exempt and never peers, a meter is a node between its boundary node and
the devices whose metered ports it reads (directly or through exempt controllers), and what a meter publishes must
equal what it reads in every step; a gap is never absorbed.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, Dict, List, Optional, Sequence, Tuple

import json
import re

import numpy as np
import pandas as pd
import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.configuration import PhysicsConfig
from hisim.config import ComponentID
from hisim.energy_port import EnergyPort, FluidLoop, LoopFluid, LoopQuantity, MeteredExchange
from hisim.postprocessing.energy_balance import EnergyBalanceReport
from hisim.postprocessing.energy_balance.check import RoleTotals
from hisim.postprocessing.energy_balance.ports import DeclaredPorts, LoopColumns, Peer, PeerKind, Wiring
from hisim.postprocessing.energy_balance.sankey import SankeyDiagram
from hisim.postprocessing.postprocessing_main import PostProcessor
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.setup_rules.energy_ports import EnergyPortWiringError, InputPortPairs
from hisim.setup_rules.kinds import SetupKind
from hisim.setup_rules.results import EnergyBalanceError
from hisim.setup_rules.subjects import BuiltSystem
from tests import functions_for_testing as fft

CONSUMPTION, PRODUCTION, LOSS, STORED = lt.EnergyRole.CONSUMPTION, lt.EnergyRole.PRODUCTION, lt.EnergyRole.LOSS, lt.EnergyRole.STORED_CHANGE
SH = lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT
ELECTRICITY = lt.EnergyBalanceCarrier.ELECTRICITY
GAS = lt.EnergyBalanceCarrier.NATURAL_GAS
SOLAR = lt.EnergyBalanceCarrier.SOLAR
HYDROGEN = lt.EnergyBalanceCarrier.HYDROGEN

#: (component, field, unit, port or None, values per step)
Column = Tuple[str, str, lt.Units, Optional[EnergyPort], Sequence[float]]


def output(component: str, field: str, unit: lt.Units, port: Optional[EnergyPort]) -> cp.ComponentOutput:
    """One output of a synthetic component."""
    return cp.ComponentOutput(
        component, field, lt.LoadTypes.HEATING, unit, energy_port=port, component_id=ComponentID(component)
    )


def wired_input(
    field: str, source: Optional[str], source_field: Optional[str], port: Optional[EnergyPort] = None
) -> SimpleNamespace:
    """An input connected to ``source.source_field`` (None: to nothing), as the wiring leaves it; ``port`` its port."""
    return SimpleNamespace(field_name=field, src_object_name=source, src_field_name=source_field, energy_port=port)


class Meter(cp.MeterComponent):
    """A stand-in electricity meter: a node, it publishes the grid import and export in W."""

    def metered_exchanges(self) -> Tuple[MeteredExchange, ...]:
        """The grid import and export."""
        return (MeteredExchange(ELECTRICITY, "FromGridInWatt", "ToGridInWatt"),)


class GasMeter(cp.MeterComponent):
    """A stand-in gas meter: a node, it publishes the natural gas bought in kWh."""

    def metered_exchanges(self) -> Tuple[MeteredExchange, ...]:
        """The gas bought."""
        return (MeteredExchange(GAS, "GasFromGrid"),)


class SilentMeter(cp.MeterComponent):
    """A stand-in meter that declares no metered exchange: exempt by its kind, since it publishes nothing to check."""


class Manager(cp.L2ControllerComponent):
    """A stand-in energy manager: exempt by its kind."""


class Controller(cp.L1ControllerComponent):
    """A stand-in L1 controller: exempt by its kind."""


class Helper(cp.PhysicsComponent):
    """A stand-in physics helper that states why it declares no port."""

    ENERGY_PORTS_EXEMPT_BECAUSE = "it sums two inputs, which moves no energy"


def stand_in(
    name: str, component_class: Optional[type], component_inputs: List[SimpleNamespace], outputs: List[Any]
) -> Any:
    """A component stand-in carrying its name, wiring and outputs; of ``component_class`` when one is given."""
    if component_class is None:
        return SimpleNamespace(component_name=name, inputs=component_inputs, outputs=outputs)
    component: Any = object.__new__(component_class)
    component.component_name = name
    component.inputs = component_inputs
    component.outputs = outputs
    return component


def report(
    columns: Sequence[Column],
    seconds_per_timestep: int = 900,
    inputs: Optional[Dict[str, List[SimpleNamespace]]] = None,
    extra_components: Sequence[str] = (),
    classes: Optional[Dict[str, type]] = None,
) -> EnergyBalanceReport:
    """The balance report of a run whose result table has ``columns``; ``classes`` gives stand-ins a kind."""
    outputs = [output(component, field, unit, port) for component, field, unit, port, _ in columns]
    steps = len(columns[0][4])
    table = pd.DataFrame(
        np.array([values for *_, values in columns], dtype=float).T.reshape(steps, len(columns)),
        index=pd.date_range("2021-01-01", periods=steps, freq=f"{seconds_per_timestep}s"),
    )
    names: List[str] = []
    for component, *_ in columns:
        if component not in names:
            names.append(component)
    names.extend(extra_components)
    components: List[Any] = [
        stand_in(name, (classes or {}).get(name), (inputs or {}).get(name, []), [o for o in outputs if o.component_name == name])
        for name in names
    ]
    return EnergyBalanceReport(table, outputs, components, seconds_per_timestep)


def loop_end(component_name: str, loop: FluidLoop, names: Dict[LoopQuantity, str]) -> cp.FluidLoopPortSet:
    """One end of a hand-built fluid loop, each tagged quantity naming a stand-in channel."""
    return cp.FluidLoopPortSet(
        component_name, loop, {quantity: SimpleNamespace(field_name=name) for quantity, name in names.items()}
    )


def loop_report(
    mass_flow_in_kg_per_second: Sequence[float],
    supply_temperature_in_celsius: Sequence[float],
    return_temperature_in_celsius: Sequence[float],
    *,
    seconds_per_timestep: int = 900,
    design_supply_temperature_in_celsius: Optional[float] = None,
    receiver_books_ports: bool = True,
) -> EnergyBalanceReport:
    """The balance report of one boiler-to-tank fluid loop over a few hand-built steps.

    The boiler publishes the flow and the supply, the tank the return. The tank's receiving end may declare the floor
    heating's design supply limit; the boiler's end never does. With ``receiver_books_ports`` false the tank declares
    its end but books no ports in the balance, as a heat distribution system without a buffer does (hisim-pnw7).
    """
    columns: List[Column] = [
        ("Boiler", "Flow", lt.Units.KG_PER_SEC, None, mass_flow_in_kg_per_second),
        ("Boiler", "Supply", lt.Units.CELSIUS, None, supply_temperature_in_celsius),
        ("Tank", "Return", lt.Units.CELSIUS, None, return_temperature_in_celsius),
    ]
    outputs = [output(component, field, unit, port) for component, field, unit, port, _ in columns]
    steps = len(mass_flow_in_kg_per_second)
    table = pd.DataFrame(
        np.array([values for *_, values in columns], dtype=float).T.reshape(steps, len(columns)),
        index=pd.date_range("2021-01-01", periods=steps, freq=f"{seconds_per_timestep}s"),
    )
    source = None if design_supply_temperature_in_celsius is None else "EmitterDesign.at(FLOORHEATING, 35.0, 28.0)"
    boiler_loop = FluidLoop("space_heating", carrier=SH, fluid=LoopFluid.WATER, supplies=True, may_cool=False, pumps=True)
    tank_loop = FluidLoop(
        "generator",
        carrier=SH,
        fluid=LoopFluid.WATER,
        supplies=False,
        may_cool=False,
        pumps=False,
        design_supply_temperature_in_celsius=design_supply_temperature_in_celsius,
        design_limit_source=source,
    )
    boiler_end = loop_end(
        "Boiler",
        boiler_loop,
        {LoopQuantity.FLOW_OUT: "Flow", LoopQuantity.TEMPERATURE_OUT: "Supply", LoopQuantity.TEMPERATURE_IN: "Return"},
    )
    tank_end = loop_end(
        "Tank",
        tank_loop,
        {LoopQuantity.FLOW_IN: "Flow", LoopQuantity.TEMPERATURE_IN: "Supply", LoopQuantity.TEMPERATURE_OUT: "Return"},
    )
    inputs = {
        "Boiler": [wired_input("Return", "Tank", "Return")],
        "Tank": [wired_input("Flow", "Boiler", "Flow"), wired_input("Supply", "Boiler", "Supply")],
    }
    components: List[Any] = [
        SimpleNamespace(
            component_name=name,
            inputs=inputs[name],
            outputs=[channel for channel in outputs if channel.component_name == name],
            port_sets=lambda end=end: (end,),
            port_sets_in_the_energy_balance=lambda end=end, books=books: (end,) if books else (),
        )
        for name, end, books in (("Boiler", boiler_end, True), ("Tank", tank_end, receiver_books_ports))
    ]
    return EnergyBalanceReport(table, outputs, components, seconds_per_timestep)


def vessel(generator_watt: float, draw_watt_hour: float, loss_watt: float, stored_watt_hour: float) -> List[Column]:
    """A vessel's four ports over one 900 s step: generator heat in W, draw in Wh, loss in W, storage change in Wh."""
    return [
        ("Tank", "HeatIn", lt.Units.WATT, EnergyPort(CONSUMPTION, SH), [generator_watt]),
        ("Tank", "HeatOut", lt.Units.WATT_HOUR, EnergyPort(PRODUCTION, SH), [draw_watt_hour]),
        ("Tank", "Loss", lt.Units.WATT, EnergyPort(LOSS, SH), [loss_watt]),
        ("Tank", "Stored", lt.Units.WATT_HOUR, EnergyPort(STORED, SH), [stored_watt_hour]),
    ]


# --- the contract --------------------------------------------------------------------------------------------


@pytest.mark.base
def test_an_energy_port_on_an_output_that_is_neither_power_nor_energy_is_refused() -> None:
    """A temperature cannot carry energy: the output is refused when it is declared."""
    with pytest.raises(ValueError, match="power or an energy"):
        output("Tank", "Temperature", lt.Units.CELSIUS, EnergyPort(PRODUCTION, SH))


@pytest.mark.base
def test_a_port_naming_its_environment_goes_there_whoever_reads_it() -> None:
    """A port naming its environment goes there whatever its carrier, even when a declared component reads it."""
    named = EnergyPort(
        PRODUCTION, lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT, environment=lt.EnvironmentNode.HOT_WATER_USE
    )
    assert named.default_boundary() == "hot water drawn at the taps"
    balance_report = report(
        [
            ("Tank", "Tap", lt.Units.KWH, named, [0.5]),
            ("Tank", "Loss", lt.Units.KWH, EnergyPort(LOSS, lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT), [-0.5]),
            ("Sink", "Loss", lt.Units.KWH, EnergyPort(LOSS, SH), [0.0]),
        ],
        inputs={"Sink": [wired_input("Tap", "Tank", "Tap")]},
    )
    (tap,) = [series for series in balance_report.declared.by_component["Tank"] if series.channel == "Tap"]
    assert tap.peer == Peer(PeerKind.BOUNDARY, "hot water drawn at the taps")


@pytest.mark.base
@pytest.mark.parametrize(
    ("port", "boundary"),
    [
        (EnergyPort(CONSUMPTION, ELECTRICITY), None),
        (EnergyPort(PRODUCTION, ELECTRICITY), None),
        (EnergyPort(LOSS, ELECTRICITY), "heat loss to outdoors"),
        (EnergyPort(CONSUMPTION, GAS), "natural gas supply"),
        (EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.HEATING_OIL), "heating oil supply"),
        (EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.WOOD_CHIPS), "wood chips supply"),
        (EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.DISTRICT_HEAT), "district heat supply"),
        (EnergyPort(PRODUCTION, GAS), None),
        (EnergyPort(LOSS, GAS), "heat loss to outdoors"),
        (EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT), "ambient heat source"),
        (EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT), "ambient heat sink"),
        (EnergyPort(CONSUMPTION, SOLAR), "sun"),
        (EnergyPort(PRODUCTION, SOLAR), None),
        (EnergyPort(LOSS, SOLAR), "unconverted sunlight"),
        (EnergyPort(CONSUMPTION, SH), None),
        (EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.ROOM_HEAT), None),
        (EnergyPort(LOSS, lt.EnergyBalanceCarrier.ROOM_HEAT), "heat loss to outdoors"),
    ],
)
def test_every_carrier_has_the_boundary_default_of_the_spec(port: EnergyPort, boundary: Optional[str]) -> None:
    """Spec §4.3: bought carriers from their supply, losses to their two sinks (D-e); electricity and heat have none (Q-J)."""
    assert port.default_boundary() == boundary


@pytest.mark.base
@pytest.mark.parametrize("carrier", list(lt.EnergyBalanceCarrier))
def test_a_loss_goes_to_unconverted_sunlight_when_it_is_sunlight_and_to_heat_loss_to_outdoors_otherwise(
    carrier: lt.EnergyBalanceCarrier,
) -> None:
    """A ``LOSS`` port with no peer goes to one of two sinks, chosen by its carrier alone (device-location spec, D-e).

    The sunlight a PV module or a collector does not convert goes to "unconverted sunlight", every other loss, of
    whichever carrier, ends as heat outside the house in "heat loss to outdoors"; no loss goes to the retired single
    sink "outdoors". A port that names its node keeps it.

    Catches: a new carrier whose loss finds no boundary, a solar loss mixed into the house's heat loss again, and the
    carrier rule overriding a node a port names itself.
    """
    expected = (
        lt.EnvironmentNode.UNCONVERTED_SUNLIGHT
        if carrier == lt.EnergyBalanceCarrier.SOLAR
        else lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS
    )
    assert EnergyPort(LOSS, carrier).default_boundary() == expected.value
    assert "outdoors" not in {node.value for node in lt.EnvironmentNode}
    assert EnergyPort(LOSS, carrier, environment=lt.EnvironmentNode.AMBIENT_HEAT_SINK).default_boundary() == "ambient heat sink"


@pytest.mark.base
@pytest.mark.parametrize(
    ("role", "carrier", "environment", "refusal"),
    [
        (CONSUMPTION, ELECTRICITY, lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS, "is metered and names no environment"),
        (PRODUCTION, ELECTRICITY, lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS, "is metered and names no environment"),
        (CONSUMPTION, GAS, lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS, "is metered and names no environment"),
        (CONSUMPTION, lt.EnergyBalanceCarrier.DISTRICT_HEAT, lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS, "is metered and names no environment"),
        (CONSUMPTION, ELECTRICITY, lt.EnvironmentNode.GRID_IMPORT, "cannot name 'grid import'"),
        (LOSS, ELECTRICITY, lt.EnvironmentNode.GRID_EXPORT, "cannot name 'grid export'"),
        (PRODUCTION, SH, lt.EnvironmentNode.GRID_EXPORT, "cannot name 'grid export'"),
    ],
)
def test_a_port_cannot_name_an_environment_that_takes_its_flow_past_every_meter(
    role: lt.EnergyRole, carrier: lt.EnergyBalanceCarrier, environment: lt.EnvironmentNode, refusal: str
) -> None:
    """A metered port's peer is its meter, and the grid is reached only through the meter (Q-J): both are refused.

    A loss of electricity may still name its boundary, and a heat port any node but the grid.
    """
    with pytest.raises(ValueError, match=refusal):
        EnergyPort(role, carrier, environment=environment)
    assert EnergyPort(LOSS, ELECTRICITY, environment=lt.EnvironmentNode.AMBIENT_HEAT_SINK).default_boundary() == "ambient heat sink"
    assert not EnergyPort(LOSS, ELECTRICITY).is_metered and EnergyPort(CONSUMPTION, GAS).is_metered


@pytest.mark.base
def test_a_metered_exchange_names_a_metered_carrier_and_two_distinct_outputs() -> None:
    """A meter counts electricity or a bought carrier, with one output per direction."""
    with pytest.raises(ValueError, match="got 'FlowInWatt' for both"):
        MeteredExchange(ELECTRICITY, "FlowInWatt", "FlowInWatt")
    with pytest.raises(ValueError, match="not space_heating_heat"):
        MeteredExchange(SH, "HeatInWatt")
    assert MeteredExchange(GAS, "GasFromGrid").export_output is None


@pytest.mark.base
@pytest.mark.parametrize(
    ("port", "refusal"),
    [
        (EnergyPort(CONSUMPTION, SH), None),
        (EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.COOLING), None),
        (EnergyPort(CONSUMPTION, SH, negated=True), None),
        (EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY), None),
        (EnergyPort(LOSS, SH), "no exchange with its source"),
        (EnergyPort(STORED, SH), "no exchange with its source"),
        (EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.ROOM_HEAT, environment=lt.EnvironmentNode.RESIDENTS), "names the environment"),
        (EnergyPort(CONSUMPTION, ELECTRICITY), "is metered"),
        (EnergyPort(PRODUCTION, GAS), "is metered"),
        (EnergyPort(CONSUMPTION, HYDROGEN), "is metered"),
    ],
)
def test_an_input_port_is_an_unmetered_exchange_with_its_source(port: EnergyPort, refusal: Optional[str]) -> None:
    """An input port in W is consumption or production of a carrier no meter counts, and names no environment (D9)."""
    if refusal is None:
        port.check_fits_an_input("Building", "HeatIn", lt.Units.WATT)
        assert cp.ComponentInput("Building", "HeatIn", lt.LoadTypes.HEATING, lt.Units.WATT, False, energy_port=port)
        return
    with pytest.raises(ValueError, match=f"input Building.HeatIn .*{refusal}"):
        port.check_fits_an_input("Building", "HeatIn", lt.Units.WATT)
    with pytest.raises(ValueError, match=refusal):
        cp.ComponentInput("Building", "HeatIn", lt.LoadTypes.HEATING, lt.Units.WATT, False, energy_port=port)


@pytest.mark.base
@pytest.mark.parametrize("port", [EnergyPort(CONSUMPTION, HYDROGEN), EnergyPort(PRODUCTION, HYDROGEN), EnergyPort(CONSUMPTION, GAS)])
def test_an_input_port_of_a_bought_fuel_fits_its_mass_flow_from_another_component(port: EnergyPort) -> None:
    """A fuel handed over between two components passes no meter: its port fits an input in kg/s (hisim-m4tx).

    Catches the rule of D9 applied to a mass flow, which would leave a tank unable to book the hydrogen an
    electrolyzer hands it on the wire that carries it.
    """
    port.check_fits_an_input("Tank", "HydrogenIn", lt.Units.KG_PER_SEC)
    assert cp.ComponentInput("Tank", "HydrogenIn", lt.LoadTypes.GREEN_HYDROGEN, lt.Units.KG_PER_SEC, False, energy_port=port)


@pytest.mark.base
def test_an_input_port_must_be_a_power_or_an_energy() -> None:
    """An input in °C cannot carry energy, nor a heat input in kg/s: refused when it is declared, as an output is."""
    with pytest.raises(ValueError, match="power or an energy"):
        cp.ComponentInput("Tank", "Supply", lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, False, energy_port=EnergyPort(CONSUMPTION, SH))
    with pytest.raises(ValueError, match="power or an energy, or the mass flow"):
        cp.ComponentInput("Tank", "Flow", lt.LoadTypes.WATER, lt.Units.KG_PER_SEC, False, energy_port=EnergyPort(CONSUMPTION, SH))


@pytest.mark.base
@pytest.mark.parametrize(
    ("first", "second", "pairs"),
    [
        (EnergyPort(PRODUCTION, SH), EnergyPort(CONSUMPTION, SH), True),
        (EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.COOLING), EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.COOLING), True),
        (EnergyPort(PRODUCTION, SH), EnergyPort(PRODUCTION, SH), False),
        (EnergyPort(CONSUMPTION, SH), EnergyPort(CONSUMPTION, SH), False),
        (EnergyPort(PRODUCTION, SH), EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.COOLING), False),
        (EnergyPort(LOSS, SH), EnergyPort(CONSUMPTION, SH), False),
        (EnergyPort(STORED, SH), EnergyPort(PRODUCTION, SH), False),
    ],
)
def test_two_ports_pair_when_they_book_the_two_ends_of_one_transfer(
    first: EnergyPort, second: EnergyPort, pairs: bool
) -> None:
    """The same carrier, one consumption and the other production, in either order; nothing else pairs."""
    assert first.pairs_with(second) is pairs and second.pairs_with(first) is pairs


@pytest.mark.base
@pytest.mark.parametrize(
    ("unit", "seconds", "factor"),
    [
        (lt.Units.WATT, 900, 0.25e-3),
        (lt.Units.KILOWATT, 3600, 1.0),
        (lt.Units.WATT_HOUR, 900, 1e-3),
        (lt.Units.KWH, 60, 1.0),
        (lt.Units.KWH_PER_TIMESTEP, 60, 1.0),
        (lt.Units.JOULE, 60, 1 / 3.6e6),
        (lt.Units.KILOJOULE, 60, 1 / 3.6e3),
    ],
)
def test_every_power_and_energy_unit_converts_to_kilowatt_hours_per_step(
    unit: lt.Units, seconds: int, factor: float
) -> None:
    """A power is multiplied by the timestep, an energy taken per step; validate_unit accepts both for any carrier."""
    for carrier in (SH, ELECTRICITY, HYDROGEN):
        EnergyPort.validate_unit(unit, carrier)
        assert EnergyPort.kilowatt_hours_per_step(unit, seconds, carrier) == pytest.approx(factor)


@pytest.mark.base
@pytest.mark.parametrize(
    ("carrier", "load_type"),
    [
        (HYDROGEN, lt.LoadTypes.GREEN_HYDROGEN),
        (GAS, lt.LoadTypes.GAS),
        (lt.EnergyBalanceCarrier.HEATING_OIL, lt.LoadTypes.OIL),
        (lt.EnergyBalanceCarrier.PELLETS, lt.LoadTypes.PELLETS),
        (lt.EnergyBalanceCarrier.WOOD_CHIPS, lt.LoadTypes.WOOD_CHIPS),
    ],
)
def test_a_fuel_s_mass_flow_converts_by_the_lower_heating_value_physics_config_states(
    carrier: lt.EnergyBalanceCarrier, load_type: lt.LoadTypes
) -> None:
    """1 kg/s over 900 s is 900 kg, times the fuel's lower heating value from PhysicsConfig, the one source.

    For hydrogen 900 kg at 119.96 MJ/kg are 29,989 kWh. Catches a conversion without the step, a heating value of
    another fuel or a constant of its own beside PhysicsConfig's.
    """
    lower_heating_value = PhysicsConfig.get_properties_for_energy_carrier(load_type).lower_heating_value_in_joule_per_kg
    assert EnergyPort.lower_heating_value_in_joule_per_kg(carrier) == lower_heating_value > 0.0
    EnergyPort.validate_unit(lt.Units.KG_PER_SEC, carrier)
    assert EnergyPort.kilowatt_hours_per_step(lt.Units.KG_PER_SEC, 900, carrier) == pytest.approx(900 * lower_heating_value / 3.6e6, rel=1e-15)
    if carrier == HYDROGEN:
        assert EnergyPort.kilowatt_hours_per_step(lt.Units.KG_PER_SEC, 900, carrier) == pytest.approx(29989.43, rel=1e-6)


@pytest.mark.base
@pytest.mark.parametrize("carrier", [ELECTRICITY, SH, lt.EnergyBalanceCarrier.DIESEL, lt.EnergyBalanceCarrier.DISTRICT_HEAT])
def test_a_mass_flow_of_a_carrier_without_a_stated_heating_value_is_refused(carrier: lt.EnergyBalanceCarrier) -> None:
    """Only a fuel with a lower heating value in PhysicsConfig is counted in kg/s; diesel has none yet."""
    with pytest.raises(ValueError, match=f"mass flow .* not <Units.KG_PER_SEC: 'kg/s'> for {carrier.value}"):
        EnergyPort.validate_unit(lt.Units.KG_PER_SEC, carrier)
    with pytest.raises(ValueError, match="no stated lower heating value"):
        EnergyPort.lower_heating_value_in_joule_per_kg(carrier)
    with pytest.raises(ValueError, match="power or an energy, or the mass flow"):
        output("Pipe", "Flow", lt.Units.KG_PER_SEC, EnergyPort(PRODUCTION, carrier))


@pytest.mark.base
def test_validate_unit_refuses_what_is_neither_power_nor_energy() -> None:
    """The unit check stands on its own, without a timestep."""
    with pytest.raises(ValueError, match="power or an energy"):
        EnergyPort.validate_unit(lt.Units.CELSIUS, HYDROGEN)


@pytest.mark.base
def test_role_totals_refuse_a_role_they_do_not_know() -> None:
    """Every role is named; anything else raises instead of being booked as a storage change."""
    totals = RoleTotals()
    for role in lt.EnergyRole:
        totals.add(role, 1.0)
    assert totals.as_dict()["residual_kwh"] == pytest.approx(-2.0)
    with pytest.raises(ValueError, match="not an energy role"):
        totals.add("heat", 1.0)  # type: ignore[arg-type]


# --- the check -----------------------------------------------------------------------------------------------


@pytest.mark.base
def test_a_vessel_whose_ports_close_passes_with_power_converted_by_the_timestep() -> None:
    """4 kW for 900 s is 1 kWh in; 0.7 kWh drawn, 0.2 kW lost (0.05 kWh), 0.25 kWh stored: residual 0."""
    balance_report = report(vessel(4000.0, 700.0, 200.0, 250.0))

    (balance,) = balance_report.balances
    assert balance.closes
    assert balance.totals.consumption_in_kilowatt_hour == pytest.approx(1.0)
    assert balance.totals.loss_in_kilowatt_hour == pytest.approx(0.05)
    assert balance.residual == pytest.approx(0.0, abs=1e-15)
    assert balance.throughput == pytest.approx(1.0)


@pytest.mark.base
def test_the_same_energy_as_power_at_3600_s_and_as_energy_closes() -> None:
    """1 kW for one hour in, 1000 Wh out: W and Wh meet at the timestep."""
    balance_report = report(
        [
            ("Pipe", "In", lt.Units.KILOWATT, EnergyPort(CONSUMPTION, SH), [1.0]),
            ("Pipe", "Out", lt.Units.WATT_HOUR, EnergyPort(PRODUCTION, SH), [1000.0]),
        ],
        seconds_per_timestep=3600,
    )
    assert balance_report.balances[0].closes


@pytest.mark.base
def test_a_leaking_vessel_fails_and_reports_its_worst_step(tmp_path: Path) -> None:
    """1 kWh in, 0.5 kWh accounted for: 50 % of the throughput is missing; the report says so."""
    balance_report = report(vessel(4000.0, 300.0, 200.0, 150.0))

    (balance,) = balance_report.balances
    assert not balance.closes
    assert balance.residual == pytest.approx(0.5)
    assert balance.residual_percent == pytest.approx(50.0)

    written = json.loads(balance_report.write(str(tmp_path), with_html=False).read_text())
    (entry,) = written["components"]
    assert written["verdict"] == entry["verdict"] == "does_not_close"
    assert entry["worst_step"] == {
        "index": 0,
        "time": "2021-01-01T00:00:00",
        "residual_kwh": pytest.approx(0.5),
        "throughput_kwh": pytest.approx(1.0),
    }
    assert entry["carriers"]["space_heating_heat"]["residual_kwh"] == pytest.approx(0.5)


@pytest.mark.base
@pytest.mark.parametrize(("accounted", "closes"), [(1.0 - 0.999e-3, True), (1.0 - 1.001e-3, False)])
def test_a_step_closes_up_to_a_tenth_of_a_percent_of_its_throughput(accounted: float, closes: bool) -> None:
    """1 kWh in: 0.999 per mille missing closes, 1.001 per mille does not."""
    balance_report = report(
        [
            ("Pipe", "In", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), [1.0]),
            ("Pipe", "Out", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [accounted]),
        ]
    )
    assert balance_report.balances[0].closes is closes


@pytest.mark.base
@pytest.mark.parametrize(("residual", "closes"), [(0.9e-6, True), (1.1e-6, False)])
def test_a_step_with_nothing_passing_may_carry_a_microkilowatt_hour(residual: float, closes: bool) -> None:
    """A step whose only flow is a stray micro-kWh closes up to 1e-6 kWh of residual, not 0.1 % of it."""
    values = [0.0] * 1000
    values[3] = residual
    balance_report = report(
        [
            ("Pipe", "In", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), values),
            ("Pipe", "Big", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), [0.0, 1.0] + [0.0] * 998),
            ("Pipe", "Out", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [0.0, 1.0] + [0.0] * 998),
        ]
    )
    assert bool(balance_report.balances[0].step_failures.any()) is not closes
    assert balance_report.balances[0].closes is closes


@pytest.mark.base
def test_small_residuals_on_every_step_still_fail_the_annual_rule() -> None:
    """1000 steps of 0.1 Wh each, 0.9 mWh missing per step: each step is under 1e-6 kWh, the run is 0.9 % short."""
    balance_report = report(
        [
            ("Pipe", "In", lt.Units.WATT_HOUR, EnergyPort(CONSUMPTION, SH), [0.1] * 1000),
            ("Pipe", "Out", lt.Units.WATT_HOUR, EnergyPort(PRODUCTION, SH), [0.1 - 0.0009] * 1000),
        ]
    )
    (balance,) = balance_report.balances
    assert not balance.step_failures.any()
    assert not balance.closes
    assert balance.residual_percent == pytest.approx(0.9)


@pytest.mark.base
def test_a_balance_that_does_not_close_fails_the_run_naming_what_and_where(tmp_path: Path) -> None:
    """The report is written first when asked; the error names component, carrier, residual and worst step."""
    leaking = report(vessel(4000.0, 300.0, 200.0, 150.0))
    with pytest.raises(EnergyBalanceError) as raised:
        PostProcessor.judge_the_results(fft.AfterRunRules.post_processing(str(tmp_path), export=True), fft.AfterRunRules.subject(leaking))
    message = str(raised.value)
    assert "component Tank" in message
    assert "residual 0.5 kWh (50 % of 1 kWh throughput)" in message
    assert "space_heating_heat 0.5 kWh" in message
    assert "worst step 0 (2021-01-01T00:00:00)" in message
    assert json.loads((tmp_path / "balance_report.json").read_text())["verdict"] == "does_not_close"
    assert isinstance(raised.value, ValueError)


@pytest.mark.base
def test_without_a_result_directory_nothing_is_written_and_the_run_still_fails(tmp_path: Path) -> None:
    """The check is independent of the files: no directory, no report, the same error."""
    with pytest.raises(EnergyBalanceError, match="Tank"):
        PostProcessor.judge_the_results(
            fft.AfterRunRules.post_processing(str(tmp_path), export=False), fft.AfterRunRules.subject(report(vessel(4000.0, 300.0, 200.0, 150.0)))
        )
    closing = report(vessel(4000.0, 700.0, 200.0, 250.0))
    # the vessel's heat has no peer (AR-09), which a demo may leave unlinked
    fft.AfterRunRules.refuse(closing, SetupKind.DEMO)
    assert closing.conclude(None) is None
    assert not list(tmp_path.iterdir())


@pytest.mark.base
def test_every_failing_component_is_named() -> None:
    """Two leaking components, one error naming both."""
    columns = vessel(4000.0, 300.0, 200.0, 150.0) + [
        ("Pipe", "In", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), [1.0]),
        ("Pipe", "Out", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [0.5]),
    ]
    with pytest.raises(EnergyBalanceError) as raised:
        fft.AfterRunRules.refuse(report(columns))
    assert "component Tank" in str(raised.value) and "component Pipe" in str(raised.value)


@pytest.mark.base
def test_the_post_processor_fails_the_run_whatever_the_options(tmp_path: Path) -> None:
    """Without EXPORT_ENERGY_BALANCE the files are not written, and the run fails all the same; with it, both."""
    for options, written in (([], False), ([PostProcessingOptions.EXPORT_ENERGY_BALANCE], True)):
        directory = tmp_path / str(written)
        directory.mkdir()
        ppdt = fft.AfterRunRules.post_processing(str(directory), export=bool(options))
        with pytest.raises(EnergyBalanceError, match="Tank"):
            PostProcessor.judge_the_results(ppdt, fft.AfterRunRules.subject(report(vessel(4000.0, 300.0, 200.0, 150.0))))
        assert (directory / "balance_report.json").exists() is written


@pytest.mark.base
@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_port_that_is_not_finite_fails_the_run_naming_the_port_and_its_first_step(
    bad: float, tmp_path: Path
) -> None:
    """A NaN or an infinity in a declared port fails before anything is written."""
    columns: List[Column] = [
        ("Pipe", "In", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), [1.0, bad, bad]),
        ("Pipe", "Out", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [1.0, 1.0, 1.0]),
    ]
    with pytest.raises(EnergyBalanceError) as raised:
        PostProcessor.judge_the_results(fft.AfterRunRules.post_processing(str(tmp_path), export=True), fft.AfterRunRules.subject(report(columns)))
    assert "energy port Pipe.In (consumption, space_heating_heat)" in str(raised.value)
    assert "at step 1 (2021-01-01T00:15:00), in 2 steps in all" in str(raised.value)
    assert "Pipe.Out" not in str(raised.value)
    assert not list(tmp_path.iterdir())


@pytest.mark.base
def test_a_component_without_ports_is_undeclared_never_failing(tmp_path: Path) -> None:
    """A component with no declared port is listed as undeclared; the run passes."""
    balance_report = report(
        [("Tank", "Temperature", lt.Units.CELSIUS, None, [40.0]), *vessel(4000.0, 700.0, 200.0, 250.0)],
        extra_components=["Weather"],
    )
    # the vessel's heat has no peer (AR-09), which a demo may leave unlinked
    fft.AfterRunRules.refuse(balance_report, SetupKind.DEMO)
    report_path = balance_report.conclude(str(tmp_path), with_html=False)
    assert report_path is not None
    written = json.loads(report_path.read_text())

    assert written["verdict"] == "closes"
    assert written["undeclared"] == [{"component": "Weather", "class": "SimpleNamespace"}]
    assert [entry["component"] for entry in written["components"]] == ["Tank"]


@pytest.mark.base
def test_a_run_in_which_nothing_declares_a_port_passes_and_says_so(tmp_path: Path) -> None:
    """No port anywhere: not an error; the report's verdict is nothing_declared."""
    balance_report = report([("Tank", "Temperature", lt.Units.CELSIUS, None, [40.0])], extra_components=["Weather"])
    fft.AfterRunRules.refuse(balance_report)
    report_path = balance_report.conclude(str(tmp_path), with_html=False)
    assert report_path is not None
    written = json.loads(report_path.read_text())
    assert written["verdict"] == "nothing_declared"
    assert written["components"] == [] and written["links"] == []
    assert [entry["component"] for entry in written["undeclared"]] == ["Tank", "Weather"]


@pytest.mark.base
def test_a_balance_that_closes_reports_no_worst_step(tmp_path: Path) -> None:
    """The worst step is a failure's; a closed balance has none."""
    balance_report = report(vessel(4000.0, 700.0, 200.0, 250.0))
    assert balance_report.balances[0].worst_step is None
    (entry,) = json.loads(balance_report.write(str(tmp_path), with_html=False).read_text())["components"]
    assert entry["worst_step"] is None


@pytest.mark.base
def test_a_negated_port_is_read_with_the_sign_of_its_role() -> None:
    """Heat leaving published as -0.7 kWh, declared negated, closes like +0.7 kWh."""
    balance_report = report(
        [
            ("Pipe", "In", lt.Units.KWH, EnergyPort(CONSUMPTION, SH), [0.7]),
            ("Pipe", "Out", lt.Units.KWH, EnergyPort(PRODUCTION, SH, negated=True), [-0.7]),
        ]
    )
    assert balance_report.balances[0].closes


# --- the Sankey ----------------------------------------------------------------------------------------------


def chain(received_watt_hour: float = 699.6) -> EnergyBalanceReport:
    """A boiler (undeclared) feeds a tank, the tank a radiator loop, the loop the building (undeclared).

    The tank books the boiler's heat on an input port. The tank sends 0.7 kWh, which the loop reads; the loop books,
    on an input port, a second output of the tank that carries no port, 0.6996 kWh: 0.4 Wh, within the tolerance, is
    sent but not received. (A transfer booked on one wire cannot disagree; a receiver booking another column than
    the one the sender books is what the link check catches.) The loop loses 0.05 kWh it does not declare, so it
    carries a residual of 0.05 kWh, beyond the tolerance. One 900 s step.
    """
    columns: List[Column] = [
        ("Tank", "HeatOut", lt.Units.WATT_HOUR, EnergyPort(PRODUCTION, SH), [700.0]),
        ("Tank", "HeatOutForTheLoop", lt.Units.WATT_HOUR, None, [received_watt_hour]),
        ("Tank", "Loss", lt.Units.WATT, EnergyPort(LOSS, SH), [200.0]),
        ("Tank", "Stored", lt.Units.WATT_HOUR, EnergyPort(STORED, SH), [250.0]),
        ("Loop", "Delivered", lt.Units.WATT_HOUR, EnergyPort(PRODUCTION, SH), [received_watt_hour - 50.0]),
        ("Pump", "Power", lt.Units.WATT, EnergyPort(CONSUMPTION, ELECTRICITY), [100.0]),
        ("Boiler", "Flow", lt.Units.WATT, None, [4000.0]),
    ]
    inputs = {
        "Tank": [wired_input("FlowFromBoiler", "Boiler", "Flow", EnergyPort(CONSUMPTION, SH))],
        "Loop": [
            wired_input("HeatFromTank", "Tank", "HeatOut"),
            wired_input("Received", "Tank", "HeatOutForTheLoop", EnergyPort(CONSUMPTION, SH)),
        ],
        "Building": [wired_input("HeatFromLoop", "Loop", "Delivered")],
    }
    return report(columns, inputs=inputs, extra_components=["Building"])


def flows(diagram: Dict[str, Any]) -> Dict[Tuple[str, str], float]:
    """A diagram's links by (source, target) name."""
    names = [node["name"] for node in diagram["nodes"]]
    return {(names[link["source"]], names[link["target"]]): link["value_kwh"] for link in diagram["links"]}


@pytest.mark.base
def test_the_sankey_draws_each_transfer_once_and_only_residuals_beyond_the_tolerance() -> None:
    """Links follow the wiring and the receiver's figure is drawn.

    The loop's 0.05 kWh residual is beyond the tolerance and goes to unaccounted; the 0.4 Wh the tank sent and the
    loop did not book is within it, so it is not drawn (owner, 2026-10-20), but the report still lists it.
    """
    balance_report = chain()
    diagrams = balance_report.sankeys()
    heat = flows(diagrams["space_heating_heat"])

    assert heat == {
        ("undeclared: Boiler", "Tank"): pytest.approx(1.0),
        ("Tank", "Tank · Loss"): pytest.approx(0.05),
        ("Tank · Loss", "heat loss to outdoors"): pytest.approx(0.05),
        ("Tank", "Tank · stored"): pytest.approx(0.25),
        ("Tank", "Loop"): pytest.approx(0.6996),
        ("Loop", "undeclared: Building"): pytest.approx(0.6496),
        ("Loop", "unaccounted"): pytest.approx(0.05),
    }
    (link,) = balance_report.links
    assert link.closes and link.as_dict()["difference_kwh"] == pytest.approx(0.0004)
    kinds = {node["name"]: node["kind"] for node in diagrams["overall"]["nodes"]}
    assert kinds["undeclared: Boiler"] == "undeclared" and kinds["unaccounted"] == "unaccounted"
    assert kinds["heat loss to outdoors"] == "boundary" and kinds["Tank · stored"] == "storage" and kinds["Tank · Loss"] == "loss"
    assert kinds["unlinked"] == "unlinked"

    overall = flows(diagrams["overall"])
    assert overall[("unlinked", "Pump")] == pytest.approx(0.025)
    for node, within_tolerance in (("Tank", 0.0004), ("Loop", 0.0), ("Tank · Loss", 0.0)):
        inflow = sum(value for (_, target), value in overall.items() if target == node)
        outflow = sum(value for (source, _), value in overall.items() if source == node)
        assert inflow - outflow == pytest.approx(within_tolerance, abs=1e-12), node


@pytest.mark.base
def test_the_sankey_files_are_written_into_the_result_directory(tmp_path: Path) -> None:
    """The JSON and one HTML per view, the connected graph first, sharing one plotly.min.js."""
    chain().write(str(tmp_path))

    written = json.loads((tmp_path / "energy_sankeys" / "energy_sankey.json").read_text())
    assert list(written) == ["overall", "electricity", "space_heating_heat"]
    for name in written:
        assert (tmp_path / "energy_sankeys" / f"{name}.html").stat().st_size > 0
    assert (tmp_path / "energy_sankeys" / "plotly.min.js").exists()


@pytest.mark.base
def test_a_view_with_nothing_to_draw_stays_in_the_json_and_gets_no_html(tmp_path: Path) -> None:
    """A chiller that books 0.5 Wh of cooling: the JSON keeps the cooling view, the drawing leaves out all of it.

    Below 1 Wh a flow is not drawn (spec §4.8, hisim-sankey-readability-8e20), so the cooling view has no HTML; the
    electricity view, with 1 kWh, has one.
    """
    columns: List[Column] = [
        ("Heater", "In", lt.Units.WATT_HOUR, EnergyPort(CONSUMPTION, ELECTRICITY), [1000.0]),
        ("Heater", "Loss", lt.Units.WATT_HOUR, EnergyPort(LOSS, ELECTRICITY), [1000.0]),
        ("Chiller", "In", lt.Units.WATT_HOUR, EnergyPort(CONSUMPTION, COOLING), [0.5]),
        ("Chiller", "Loss", lt.Units.WATT_HOUR, EnergyPort(LOSS, COOLING), [0.5]),
    ]
    report(columns).write(str(tmp_path))

    written = json.loads((tmp_path / "energy_sankeys" / "energy_sankey.json").read_text())
    assert set(written) == {"overall", "electricity", "cooling", "cooling_subsystem"}
    assert written["cooling"]["links"][0]["value_kwh"] == pytest.approx(0.0005)
    assert {path.name for path in (tmp_path / "energy_sankeys").glob("*.html")} == {"overall.html", "electricity.html"}


@pytest.mark.base
def test_a_receiver_booking_more_than_was_sent_within_the_tolerance_draws_no_negative_remainder() -> None:
    """The loop books 0.7004 kWh of the tank's 0.7: no link between the tank and unaccounted, the link closes."""
    balance_report = chain(received_watt_hour=700.4)
    heat = flows(balance_report.sankeys()["space_heating_heat"])
    assert ("Tank", "unaccounted") not in heat and ("unaccounted", "Tank") not in heat
    assert heat[("Tank", "Loop")] == pytest.approx(0.7004)
    (link,) = balance_report.links
    assert link.closes and link.sent == pytest.approx(0.7) and link.received == pytest.approx(0.7004)


@pytest.mark.base
@pytest.mark.parametrize(("received_watt_hour", "percent"), [(600.0, "14.29"), (800.0, "-12.5")])
def test_a_link_whose_two_sides_disagree_fails_the_run_in_either_direction(
    received_watt_hour: float, percent: str
) -> None:
    """The tank sends 0.7 kWh; the loop booking 0.6 or 0.8 kWh of it is beyond the tolerance: the run fails."""
    balance_report = chain(received_watt_hour=received_watt_hour)
    (link,) = balance_report.failing_links
    assert (link.sender, link.receiver, link.carrier) == ("Tank", "Loop", "space_heating_heat")
    heat = flows(balance_report.sankeys()["space_heating_heat"])
    difference = (700.0 - received_watt_hour) / 1000
    edge = ("Tank", "unaccounted") if difference > 0 else ("unaccounted", "Tank")
    assert heat[edge] == pytest.approx(abs(difference)), "a difference beyond the tolerance is drawn"
    with pytest.raises(EnergyBalanceError) as raised:
        fft.AfterRunRules.refuse(balance_report)
    assert (
        f"link Tank -> Loop (space_heating_heat): Tank sends 0.7 kWh, Loop receives {received_watt_hour / 1000:g} kWh "
        f"({percent} % of the larger)"
    ) in str(raised.value)


# --- one-sided bookings between declared components (owner, 2026-10-02: always fail hard) ----------------------


def receiver_only() -> EnergyBalanceReport:
    """The loop books 0.7 kWh of heat from the tank on an input port; the tank declares ports, none on that output."""
    columns: List[Column] = [
        ("Tank", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [1.0]),
        ("Tank", "Loss", lt.Units.KWH, EnergyPort(LOSS, SH), [1.0]),
        ("Tank", "HeatOut", lt.Units.KWH, None, [0.7]),
        ("Loop", "Delivered", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [0.7]),
    ]
    inputs = {
        "Loop": [wired_input("HeatFromTank", "Tank", "HeatOut", EnergyPort(CONSUMPTION, SH))],
        "Building": [wired_input("HeatFromLoop", "Loop", "Delivered")],
    }
    return report(columns, inputs=inputs, extra_components=["Building"])


def sender_only() -> EnergyBalanceReport:
    """The tank sends 0.7 kWh of heat, read by the loop; the loop declares ports, but none receives it."""
    columns: List[Column] = [
        ("Tank", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [0.7]),
        ("Tank", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [0.7]),
        ("Loop", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [0.7]),
        ("Loop", "Delivered", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [0.7]),
    ]
    inputs = {
        "Loop": [wired_input("HeatFromTank", "Tank", "HeatOut")],
        "Building": [wired_input("HeatFromLoop", "Loop", "Delivered")],
    }
    return report(columns, inputs=inputs, extra_components=["Building"])


@pytest.mark.base
def test_a_booking_only_the_receiver_declares_fails_the_run_naming_both_the_carrier_and_the_amount(
    tmp_path: Path,
) -> None:
    """Both components declare ports, only the loop books the transfer: the link fails, the report lists it."""
    balance_report = receiver_only()
    assert all(balance.closes for balance in balance_report.balances)
    (link,) = balance_report.failing_links
    assert (link.sender, link.receiver, link.carrier, link.sent) == ("Tank", "Loop", "space_heating_heat", None)
    with pytest.raises(EnergyBalanceError) as raised:
        PostProcessor.judge_the_results(fft.AfterRunRules.post_processing(str(tmp_path), export=True), fft.AfterRunRules.subject(balance_report))
    assert (
        "link Tank -> Loop (space_heating_heat): Loop books 0.7 kWh of space_heating_heat from Tank, "
        "but Tank declares nothing sent to Loop"
    ) in str(raised.value)
    written = json.loads((tmp_path / "balance_report.json").read_text())
    (entry,) = written["links"]
    assert entry["sent_kwh"] is None and entry["received_kwh"] == pytest.approx(0.7)
    assert entry["verdict"] == "one_sided" and "declares nothing sent" in entry["reason"]
    assert written["verdict"] == "does_not_close"
    assert flows(balance_report.sankeys()["space_heating_heat"])[("Tank", "Loop")] == pytest.approx(0.7)


@pytest.mark.base
def test_a_booking_only_the_sender_declares_fails_the_run_naming_both_the_carrier_and_the_amount() -> None:
    """Both components declare ports, only the tank books the transfer: the link fails."""
    balance_report = sender_only()
    assert all(balance.closes for balance in balance_report.balances)
    (link,) = balance_report.failing_links
    assert (link.sender, link.receiver, link.received) == ("Tank", "Loop", None)
    assert link.as_dict()["sent_kwh"] == pytest.approx(0.7)
    with pytest.raises(EnergyBalanceError) as raised:
        fft.AfterRunRules.refuse(balance_report)
    assert (
        "link Tank -> Loop (space_heating_heat): Tank sends 0.7 kWh of space_heating_heat to Loop, "
        "but Loop declares nothing received from Tank"
    ) in str(raised.value)
    assert flows(balance_report.sankeys()["space_heating_heat"])[("Tank", "Loop")] == pytest.approx(0.7)


@pytest.mark.base
def test_a_one_sided_booking_toward_a_component_without_ports_passes(tmp_path: Path) -> None:
    """The tank books heat from an undeclared boiler and to an undeclared building: no link, the run passes."""
    columns: List[Column] = [
        ("Tank", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [0.7]),
        ("Boiler", "Flow", lt.Units.KWH, None, [0.7]),
    ]
    inputs = {
        "Tank": [wired_input("FlowFromBoiler", "Boiler", "Flow", EnergyPort(CONSUMPTION, SH))],
        "Building": [wired_input("HeatFromTank", "Tank", "HeatOut")],
    }
    balance_report = report(columns, inputs=inputs, extra_components=["Building"])
    fft.AfterRunRules.refuse(balance_report)
    report_path = balance_report.conclude(str(tmp_path), with_html=False)
    assert report_path is not None
    written = json.loads(report_path.read_text())
    assert written["verdict"] == "closes" and written["links"] == []
    assert [entry["component"] for entry in written["undeclared"]] == ["Boiler", "Building"]


def heated_room(cooling_watt_hour: Sequence[float]) -> EnergyBalanceReport:
    """A heat pump gives a room 0.7 kWh of space heating per step; the heat pump reads the room's cooling output.

    The room receives the heat on an input port. Its cooling output, a production port of ``COOLING`` that the heat
    pump reads through an input without a port, names the heat pump as its peer; the heat pump declares no cooling: it
    never takes heat out of the room. The room's cooling publishes ``cooling_watt_hour``, and its ventilation loses
    what the heater and the cooling leave, so both close.
    """
    cooling = list(cooling_watt_hour)
    columns: List[Column] = [
        ("Heater", "Ambient", lt.Units.KWH, EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT), [0.7] * len(cooling)),
        ("Heater", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [0.7] * len(cooling)),
        ("Room", "CoolingOut", lt.Units.WATT_HOUR, EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.COOLING), cooling),
        (
            "Room",
            "VentilationLoss",
            lt.Units.WATT_HOUR,
            EnergyPort(LOSS, lt.EnergyBalanceCarrier.ROOM_HEAT),
            [700.0 - value for value in cooling],
        ),
    ]
    inputs = {
        "Room": [wired_input("HeatIn", "Heater", "HeatOut", EnergyPort(CONSUMPTION, SH))],
        "Heater": [wired_input("RoomCooling", "Room", "CoolingOut")],
    }
    return report(columns, inputs=inputs)


@pytest.mark.base
def test_a_port_that_moves_nothing_in_the_run_books_no_transfer() -> None:
    """A room's cooling port that never cools makes no one-sided link with a heater that declares no cooling.

    Catches: a cooling port failing every run of a house whose heating system cannot cool, although no energy moves
    through it.
    """
    balance_report = heated_room([0.0, 0.0, 0.0])
    assert not balance_report.failing_links
    assert [(link.sender, link.receiver, link.carrier) for link in balance_report.links] == [
        ("Heater", "Room", "space_heating_heat")
    ]
    (cooling,) = [series for series in balance_report.declared.all_series() if series.port_name == "CoolingOut"]
    assert cooling.is_idle and cooling.peer == Peer(PeerKind.COMPONENT, "Heater")


@pytest.mark.base
def test_a_port_that_moves_energy_in_one_step_still_fails_a_one_sided_booking() -> None:
    """The room's cooling port takes 0.1 kWh out in one step, which the heater does not declare: the link fails.

    Catches: an idle-port rule that also hid a real transfer, booked by one side only.
    """
    balance_report = heated_room([0.0, 100.0, 0.0])
    (link,) = balance_report.failing_links
    assert (link.sender, link.receiver, link.carrier, link.received) == ("Room", "Heater", "cooling", None)
    assert link.sent == pytest.approx(0.1)


@pytest.mark.base
@pytest.mark.parametrize(("heat_kilowatt_hour", "listed"), [(0.0, False), (0.2, True)])
def test_a_port_without_a_peer_is_unlinked_only_when_it_moves_energy(heat_kilowatt_hour: float, listed: bool) -> None:
    """A room's heat output that no component reads is idle while it moves nothing, and unlinked once it moves heat.

    The room turns the sun's heat into space heating that it gives to nobody.

    Catches: a port that never carries anything reported as unlinked in every run (a distribution system's cooling
    direction in a house that never cools, before the building reads it), and an idle rule that hid a port carrying
    energy to nobody.
    """
    columns: List[Column] = [
        ("Room", "SunIn", lt.Units.KWH, EnergyPort(CONSUMPTION, SOLAR), [0.0, heat_kilowatt_hour]),
        ("Room", "HeatToNobody", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [0.0, heat_kilowatt_hour]),
    ]
    unlinked = [series.name for series in report(columns).declared.unlinked()]
    assert unlinked == (["Room.HeatToNobody"] if listed else [])


@pytest.mark.base
def test_a_transfer_both_declared_sides_book_alike_passes(tmp_path: Path) -> None:
    """The tank sends 0.7 kWh, the loop books it on the input that reads it: the link closes and states no reason."""
    columns: List[Column] = [
        ("Tank", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [0.7]),
        ("Tank", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [0.7]),
        ("Loop", "Delivered", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [0.7]),
    ]
    inputs = {
        "Loop": [wired_input("HeatFromTank", "Tank", "HeatOut", EnergyPort(CONSUMPTION, SH))],
        "Building": [wired_input("HeatFromLoop", "Loop", "Delivered")],
    }
    balance_report = report(columns, inputs=inputs, extra_components=["Building"])
    # the tank's electricity and the loop's heat to the undeclared building have no peer (AR-09), which a demo may leave
    fft.AfterRunRules.refuse(balance_report, SetupKind.DEMO)
    report_path = balance_report.conclude(str(tmp_path), with_html=False)
    assert report_path is not None
    (entry,) = json.loads(report_path.read_text())["links"]
    assert entry["verdict"] == "closes" and entry["reason"] is None
    assert entry["sent_kwh"] == pytest.approx(0.7) and entry["received_kwh"] == pytest.approx(0.7)


@pytest.mark.base
def test_a_sankey_is_titled_with_its_carrier_in_words() -> None:
    """The carrier's identifier is written as words in the title; ``overall`` reads "all carriers"."""
    assert SankeyDiagram.title("domestic_hot_water_heat") == "Energy flows over the run: domestic hot water heat (kWh)"
    assert SankeyDiagram.title("overall") == "Energy flows over the run: all carriers (kWh)"


# --- input ports (decision D9 of roadmap/fluid_loops_spec.md) ------------------------------------------------------

COOLING = lt.EnergyBalanceCarrier.COOLING


def distribution_and_building(
    heat_watt: Sequence[float], cooling_watt: Sequence[float], building_inputs: Optional[List[SimpleNamespace]] = None
) -> EnergyBalanceReport:
    """A distribution system that heats and cools a building on two wires, the building booking both on input ports.

    D20 of the spec: the distribution system publishes two non-negative outputs, ``HeatDeliveredInWatt`` (production
    of space heating) and ``HeatDrawnForCoolingInWatt`` (consumption of cooling), and books the same two flows from an
    undeclared heat pump on two input ports; the building reads the two outputs through ``HeatReceivedInWatt``
    (consumption of space heating) and ``HeatRemovedByCoolingInWatt`` (production of cooling), and loses what it
    receives and gives the cooling from a store. 900 s steps.
    """
    columns: List[Column] = [
        ("HDS", "HeatDeliveredInWatt", lt.Units.WATT, EnergyPort(PRODUCTION, SH), heat_watt),
        ("HDS", "HeatDrawnForCoolingInWatt", lt.Units.WATT, EnergyPort(CONSUMPTION, COOLING), cooling_watt),
        ("Building", "LossInWatt", lt.Units.WATT, EnergyPort(LOSS, SH), heat_watt),
        ("Building", "StoredCoolingInWatt", lt.Units.WATT, EnergyPort(STORED, COOLING), [-c for c in cooling_watt]),
        ("HeatPump", "HeatInWatt", lt.Units.WATT, None, heat_watt),
        ("HeatPump", "CoolingInWatt", lt.Units.WATT, None, cooling_watt),
    ]
    inputs = {
        "HDS": [
            wired_input("HeatFromGenerator", "HeatPump", "HeatInWatt", EnergyPort(CONSUMPTION, SH)),
            wired_input("CoolingToGenerator", "HeatPump", "CoolingInWatt", EnergyPort(PRODUCTION, COOLING)),
        ],
        "Building": building_inputs
        if building_inputs is not None
        else [
            wired_input("HeatReceivedInWatt", "HDS", "HeatDeliveredInWatt", EnergyPort(CONSUMPTION, SH)),
            wired_input("HeatRemovedByCoolingInWatt", "HDS", "HeatDrawnForCoolingInWatt", EnergyPort(PRODUCTION, COOLING)),
        ],
    }
    return report(columns, inputs=inputs)


@pytest.mark.base
def test_an_input_port_books_the_column_wired_to_it_with_its_source_as_the_peer() -> None:
    """The building's input port is the distribution system's column, its peer the distribution system (D9)."""
    balance_report = distribution_and_building([4000.0, 0.0, 2000.0, 0.0], [0.0, 1000.0, 0.0, 0.0])
    building = {series.channel: series for series in balance_report.declared.by_component["Building"]}
    received = building["HeatReceivedInWatt"]
    assert received.reads == ("HDS", "HeatDeliveredInWatt") and received.peer == Peer(PeerKind.COMPONENT, "HDS")
    np.testing.assert_array_equal(received.kilowatt_hours, np.array([1.0, 0.0, 0.5, 0.0]))
    assert received.as_dict()["reads"] == "HDS.HeatDeliveredInWatt" and received.as_dict()["unit"] == "W"
    hds = {series.channel: series for series in balance_report.declared.by_component["HDS"]}
    assert hds["HeatDeliveredInWatt"].peer == Peer(PeerKind.COMPONENT, "Building")
    assert hds["HeatDrawnForCoolingInWatt"].peer == Peer(PeerKind.COMPONENT, "Building")
    assert hds["HeatDeliveredInWatt"].as_dict()["reads"] is None


@pytest.mark.base
def test_heating_and_cooling_steps_are_booked_on_two_wires_alike_at_both_ends() -> None:
    """D20: heat goes to the building on one wire, cooling to the distribution system on the other; both links close.

    Each wire resolves to one column at both ends, so sender and receiver book the same numbers, and every balance
    closes in every step.
    """
    balance_report = distribution_and_building([4000.0, 0.0, 2000.0, 0.0], [0.0, 1000.0, 0.0, 400.0])
    links = {(link.sender, link.receiver, link.carrier): link for link in balance_report.links}
    heating = links[("HDS", "Building", "space_heating_heat")]
    cooling = links[("Building", "HDS", "cooling")]
    assert heating.closes and heating.sent == heating.received == pytest.approx(1.5)
    assert cooling.closes and cooling.sent == cooling.received == pytest.approx(0.35)
    assert {balance.component for balance in balance_report.balances} == {"HDS", "Building"}
    assert all(balance.closes for balance in balance_report.balances)
    assert balance_report.declared.undeclared == ["HeatPump"]
    assert [series.peer for series in balance_report.declared.by_component["HDS"][2:]] == [
        Peer(PeerKind.COMPONENT, "HeatPump")
    ] * 2
    heat = flows(balance_report.sankeys()["space_heating_heat"])
    assert heat[("HDS", "Building")] == pytest.approx(1.5)
    assert flows(balance_report.sankeys()["cooling"])[("Building", "HDS")] == pytest.approx(0.35)


def summed_flows(diagram: Dict[str, Any]) -> Dict[Tuple[str, str], float]:
    """A diagram's link values by (source, target), summing parallel links such as several electricity ports."""
    names = [node["name"] for node in diagram["nodes"]]
    totals: Dict[Tuple[str, str], float] = {}
    for link in diagram["links"]:
        pair = (names[link["source"]], names[link["target"]])
        totals[pair] = totals.get(pair, 0.0) + link["value_kwh"]
    return totals


@pytest.mark.base
def test_the_cooling_carrier_filter_and_the_cooling_subsystem_view_are_separate() -> None:
    """``cooling`` stays the pure COOLING filter; ``cooling_subsystem`` adds marked cooling electricity and rejection.

    The chiller, whose component name itself contains "Cooling", takes 3 kWh of cooling from the building, draws
    1 kWh on a cooling-only electricity port and 0.5 kWh on a hot-water electricity port, and rejects 4 kWh to the
    ambient sink; the heater's 2 kWh of electricity is no part of the cooling subsystem. Catches a repurposed
    ``cooling`` key, a cooling subsystem that drops electricity or ambient heat, a label-based match that takes the
    hot-water port too, and a fallback that takes every electricity port of the device.
    """
    cooling = lt.EnergyBalanceCarrier.COOLING
    columns: List[Column] = [
        ("Building", "CoolingOut", lt.Units.KWH, EnergyPort(PRODUCTION, cooling), [3.0]),
        ("Building", "SolarGain", lt.Units.KWH, EnergyPort(CONSUMPTION, SOLAR), [3.0]),
        (
            "CoolingChiller",
            "PowerForCooling",
            lt.Units.KWH,
            EnergyPort(CONSUMPTION, ELECTRICITY, cooling_only=True),
            [1.0],
        ),
        ("CoolingChiller", "PowerDHW", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [0.5]),
        (
            "CoolingChiller",
            "HeatToAmbient",
            lt.Units.KWH,
            EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT),
            [4.0],
        ),
        ("Heater", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [2.0]),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [14000.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "CoolingChiller": [
            wired_input("CoolingIn", "Building", "CoolingOut", EnergyPort(CONSUMPTION, cooling))
        ],
        "Meter": [
            wired_input("CoolingPower", "CoolingChiller", "PowerForCooling"),
            wired_input("DhwPower", "CoolingChiller", "PowerDHW"),
            wired_input("HeaterPower", "Heater", "Power"),
        ],
    }
    balance_report = report(columns, inputs=inputs, classes={"Meter": Meter})
    diagrams = balance_report.sankeys()
    assert flows(diagrams["cooling"]) == {("Building", "CoolingChiller"): pytest.approx(3.0)}
    assert summed_flows(diagrams["cooling_subsystem"]) == {
        ("Building", "CoolingChiller"): pytest.approx(3.0),
        ("Meter", "CoolingChiller"): pytest.approx(1.0),
        ("CoolingChiller", "ambient heat sink"): pytest.approx(4.0),
    }


@pytest.mark.base
def test_a_shared_electricity_port_enters_the_cooling_subsystem_at_its_cooling_share() -> None:
    """A reversible device draws 2.5 kWh shared electricity, 1 kWh of it for cooling: the subsystem shows 1 kWh.

    Catches a cooling subsystem using the shared port's whole heating-and-cooling electricity (which would show an
    unexplained inflow and a wrong EER), and the balance or electricity filter losing the shared flow.
    """
    cooling = lt.EnergyBalanceCarrier.COOLING
    columns: List[Column] = [
        ("Building", "CoolingOut", lt.Units.KWH, EnergyPort(PRODUCTION, cooling), [3.0]),
        ("Building", "SolarGain", lt.Units.KWH, EnergyPort(CONSUMPTION, SOLAR), [3.0]),
        (
            "SharedCoolingDevice",
            "Power",
            lt.Units.KWH,
            EnergyPort(CONSUMPTION, ELECTRICITY, cooling_share_output="PowerForCooling"),
            [2.5],
        ),
        ("SharedCoolingDevice", "PowerForCooling", lt.Units.KWH, None, [1.0]),
        (
            "SharedCoolingDevice",
            "HeatDelivered",
            lt.Units.KWH,
            EnergyPort(PRODUCTION, SH),
            [1.5],
        ),
        (
            "SharedCoolingDevice",
            "HeatToAmbient",
            lt.Units.KWH,
            EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT),
            [4.0],
        ),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [10000.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "SharedCoolingDevice": [
            wired_input("CoolingIn", "Building", "CoolingOut", EnergyPort(CONSUMPTION, cooling))
        ],
        "Meter": [wired_input("Power", "SharedCoolingDevice", "Power")],
    }
    balance_report = report(columns, inputs=inputs, classes={"Meter": Meter})
    diagrams = balance_report.sankeys()
    assert summed_flows(diagrams["electricity"])[("Meter", "SharedCoolingDevice")] == pytest.approx(2.5)
    assert summed_flows(diagrams["cooling_subsystem"]) == {
        ("Building", "SharedCoolingDevice"): pytest.approx(3.0),
        ("Meter", "SharedCoolingDevice"): pytest.approx(1.0),
        ("SharedCoolingDevice", "ambient heat sink"): pytest.approx(4.0),
    }


@pytest.mark.base
def test_passive_brine_cooling_shows_only_its_cooling_brine_pump_share_not_all_device_electricity() -> None:
    """A passive brine heat pump has 0 kWh active-cooling electricity; the view must not fall back to all electricity.

    The device draws 0 kWh on its active-cooling port, 0.5 kWh on the shared brine pump of which 0.1 kWh is while
    cooling, and 3.2 kWh for space heating, hot water and the heating rod. Catches a label or all-electricity fallback
    that would put 3.7 kWh of inflow into the cooling subsystem beside 3 kWh of cooling and show a wrong EER.
    """
    cooling = lt.EnergyBalanceCarrier.COOLING
    columns: List[Column] = [
        ("Building", "CoolingOut", lt.Units.KWH, EnergyPort(PRODUCTION, cooling), [3.0]),
        ("Building", "SolarGain", lt.Units.KWH, EnergyPort(CONSUMPTION, SOLAR), [3.0]),
        (
            "PassiveCoolingHeatPump",
            "PowerForCooling",
            lt.Units.KWH,
            EnergyPort(CONSUMPTION, ELECTRICITY, cooling_only=True),
            [0.0],
        ),
        (
            "PassiveCoolingHeatPump",
            "PowerBrinePump",
            lt.Units.KWH,
            EnergyPort(CONSUMPTION, ELECTRICITY, cooling_share_output="PowerBrinePumpForCooling"),
            [0.5],
        ),
        ("PassiveCoolingHeatPump", "PowerBrinePumpForCooling", lt.Units.KWH, None, [0.1]),
        ("PassiveCoolingHeatPump", "PowerSH", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [2.0]),
        ("PassiveCoolingHeatPump", "PowerDHW", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [1.0]),
        ("PassiveCoolingHeatPump", "PowerRod", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [0.2]),
        (
            "PassiveCoolingHeatPump",
            "HeatToAmbient",
            lt.Units.KWH,
            EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT),
            [3.1],
        ),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [14800.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "PassiveCoolingHeatPump": [
            wired_input("CoolingIn", "Building", "CoolingOut", EnergyPort(CONSUMPTION, cooling))
        ],
        "Meter": [
            wired_input("CoolingPower", "PassiveCoolingHeatPump", "PowerForCooling"),
            wired_input("BrinePump", "PassiveCoolingHeatPump", "PowerBrinePump"),
            wired_input("HeatingPower", "PassiveCoolingHeatPump", "PowerSH"),
            wired_input("DhwPower", "PassiveCoolingHeatPump", "PowerDHW"),
            wired_input("RodPower", "PassiveCoolingHeatPump", "PowerRod"),
        ],
    }
    balance_report = report(columns, inputs=inputs, classes={"Meter": Meter})
    assert summed_flows(balance_report.sankeys()["cooling_subsystem"]) == {
        ("Building", "PassiveCoolingHeatPump"): pytest.approx(3.0),
        ("Meter", "PassiveCoolingHeatPump"): pytest.approx(0.1),
        ("PassiveCoolingHeatPump", "ambient heat sink"): pytest.approx(3.1),
    }


@pytest.mark.base
def test_an_input_port_whose_input_is_not_connected_is_left_out() -> None:
    """An optional input port without a source moves nothing in this run: no series, no fault."""
    balance_report = distribution_and_building(
        [4000.0],
        [0.0],
        building_inputs=[
            wired_input("HeatReceivedInWatt", "HDS", "HeatDeliveredInWatt", EnergyPort(CONSUMPTION, SH)),
            wired_input("HeatRemovedByCoolingInWatt", None, None, EnergyPort(PRODUCTION, COOLING)),
        ],
    )
    assert [series.channel for series in balance_report.declared.by_component["Building"]] == [
        "LossInWatt",
        "StoredCoolingInWatt",
        "HeatReceivedInWatt",
    ]


@pytest.mark.base
def test_a_negated_input_port_is_read_with_the_sign_of_its_role() -> None:
    """A source publishing heat delivered as -0.7 kWh is booked +0.7 kWh by an input port declared negated."""
    balance_report = report(
        [
            ("Pipe", "Out", lt.Units.KWH, None, [-0.7]),
            ("Room", "Loss", lt.Units.KWH, EnergyPort(LOSS, SH), [0.7]),
        ],
        inputs={"Room": [wired_input("HeatIn", "Pipe", "Out", EnergyPort(CONSUMPTION, SH, negated=True))]},
    )
    (balance,) = [balance for balance in balance_report.balances if balance.component == "Room"]
    assert balance.closes


@pytest.mark.base
def test_an_input_port_reading_an_exempt_component_takes_its_fallback() -> None:
    """A controller moves no energy: an input port reading it has no component peer and, for heat, is unlinked."""
    balance_report = report(
        [
            ("Controller", "Signal", lt.Units.WATT, None, [1000.0]),
            ("Room", "Loss", lt.Units.KWH, EnergyPort(LOSS, SH), [0.25]),
        ],
        inputs={"Room": [wired_input("HeatIn", "Controller", "Signal", EnergyPort(CONSUMPTION, SH))]},
        classes={"Controller": Controller},
    )
    room = {series.channel: series for series in balance_report.declared.by_component["Room"]}
    assert room["HeatIn"].peer == Peer.unlinked()
    wiring = Wiring([])
    assert wiring.input_peer("Unknown", EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT)) == Peer(
        PeerKind.COMPONENT, "Unknown"
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("input_port", "refused"),
    [
        (EnergyPort(CONSUMPTION, SH), False),
        (EnergyPort(PRODUCTION, SH), True),
        (EnergyPort(CONSUMPTION, COOLING), True),
    ],
)
def test_an_input_port_must_pair_with_the_output_port_it_reads(input_port: EnergyPort, refused: bool) -> None:
    """The two ports of one wire state the same carrier, one consumption and the other production; else the build fails."""
    outputs = [output("Tank", "HeatOut", lt.Units.WATT, EnergyPort(PRODUCTION, SH))]
    components = [
        stand_in("Tank", None, [], outputs),
        stand_in("Loop", None, [wired_input("HeatIn", "Tank", "HeatOut", input_port)], []),
    ]
    assert len(InputPortPairs().check(BuiltSystem(components=tuple(components)))) == int(refused)
    if not refused:
        fft.EnergyPortRules.refuse_a_broken_wiring(components)
        return
    with pytest.raises(EnergyPortWiringError, match=r"the input Loop.HeatIn .* reads the energy port Tank.HeatOut"):
        fft.EnergyPortRules.refuse_a_broken_wiring(components)


def electrolyzer_and_tank(stored_kilograms: Sequence[float]) -> EnergyBalanceReport:
    """An electrolyzer hands hydrogen in kg/s to a tank, which books it on the input that reads it (hisim-m4tx).

    The electrolyzer draws 2 kW and publishes 1e-5 kg/s of hydrogen, about 1.2 kW by its lower heating value, on an
    output carrying ``EnergyPort(PRODUCTION, HYDROGEN)``, and loses the rest; the tank reads that output through an
    input carrying ``EnergyPort(CONSUMPTION, HYDROGEN)`` and stores ``stored_kilograms`` per step, booked in Wh.
    900 s steps.
    """
    hydrogen_kilograms_per_second = 1e-5
    hydrogen_watt = hydrogen_kilograms_per_second * EnergyPort.lower_heating_value_in_joule_per_kg(HYDROGEN)
    stored_watt_hour = [kilograms * EnergyPort.lower_heating_value_in_joule_per_kg(HYDROGEN) / 3600.0 for kilograms in stored_kilograms]
    steps = len(stored_kilograms)
    columns: List[Column] = [
        ("Electrolyzer", "ElectricityInWatt", lt.Units.WATT, EnergyPort(CONSUMPTION, ELECTRICITY), [2000.0] * steps),
        ("Electrolyzer", "HydrogenOutput", lt.Units.KG_PER_SEC, EnergyPort(PRODUCTION, HYDROGEN), [hydrogen_kilograms_per_second] * steps),
        ("Electrolyzer", "LossInWatt", lt.Units.WATT, EnergyPort(LOSS, ELECTRICITY), [2000.0 - hydrogen_watt] * steps),
        ("Tank", "StoredInWattHour", lt.Units.WATT_HOUR, EnergyPort(STORED, HYDROGEN), stored_watt_hour),
    ]
    inputs = {"Tank": [wired_input("ChargingHydrogenAmount", "Electrolyzer", "HydrogenOutput", EnergyPort(CONSUMPTION, HYDROGEN))]}
    return report(columns, inputs=inputs)


@pytest.mark.base
def test_hydrogen_handed_over_in_kg_per_second_links_and_closes_through_the_wire_that_carries_it() -> None:
    """The electrolyzer's hydrogen and the tank's are one column, converted by hydrogen's heating value at both ends.

    1e-5 kg/s over 900 s are 9 g, 0.29989 kWh; the tank stores them all. Catches a mass flow booked as kg instead of
    its energy, a link that the hydrogen does not find through its wire, and the tank's port given another peer.
    """
    balance_report = electrolyzer_and_tank([9e-3, 9e-3])
    links = {(link.sender, link.receiver, link.carrier): link for link in balance_report.links}
    hydrogen = links[("Electrolyzer", "Tank", "hydrogen")]
    assert hydrogen.closes and hydrogen.sent == hydrogen.received == pytest.approx(2 * 0.2998943, rel=1e-6)
    assert all(balance.closes for balance in balance_report.balances)
    tank = {series.channel: series for series in balance_report.declared.by_component["Tank"]}
    assert tank["ChargingHydrogenAmount"].peer == Peer(PeerKind.COMPONENT, "Electrolyzer")
    assert tank["ChargingHydrogenAmount"].as_dict()["unit"] == "kg/s"
    electrolyzer = {series.channel: series for series in balance_report.declared.by_component["Electrolyzer"]}
    assert electrolyzer["HydrogenOutput"].peer == Peer(PeerKind.COMPONENT, "Tank")
    assert flows(balance_report.sankeys()["hydrogen"])[("Electrolyzer", "Tank")] == pytest.approx(2 * 0.2998943, rel=1e-6)


@pytest.mark.base
def test_a_tank_that_stores_less_hydrogen_than_it_is_handed_does_not_close() -> None:
    """Of 9 g received the tank stores 6 g: 3 g, 0.09997 kWh, are on no port, and the balance fails the run.

    Catches a receiver whose hydrogen port books what it stores instead of what reaches it through the wire.
    """
    balance_report = electrolyzer_and_tank([6e-3])
    (tank,) = [balance for balance in balance_report.balances if balance.component == "Tank"]
    assert not tank.closes
    assert tank.residual == pytest.approx(3e-3 * EnergyPort.lower_heating_value_in_joule_per_kg(HYDROGEN) / 3.6e6, rel=1e-9)


@pytest.mark.base
@pytest.mark.parametrize(("name", "kind", "refusal"), [("EMS", Manager, "it is exempt"), ("Meter", Meter, "it is a meter")])
def test_an_exempt_component_or_a_meter_with_an_input_port_is_refused(name: str, kind: type, refusal: str) -> None:
    """A controller or a meter moves no energy of its own, on an input no more than on an output."""
    with pytest.raises(ValueError, match=f"{name} declares the energy port HeatIn, but {refusal}"):
        fft.AfterRunRules.refuse(
            report(
                [("Tank", "HeatOut", lt.Units.KWH, None, [1.0])],
                inputs={name: [wired_input("HeatIn", "Tank", "HeatOut", EnergyPort(CONSUMPTION, SH))]},
                extra_components=[name],
                classes={name: kind},
            )
        )


@pytest.mark.base
def test_a_port_of_a_component_that_moves_nothing_is_refused_naming_the_reason() -> None:
    """An exempt component's port names its reason; a meter's says it is a meter; any other passes."""
    meters = {"Meter": frozenset({ELECTRICITY})}
    exempt_fault = DeclaredPorts.node_port_fault("EMS", "Power", {"EMS": "it decides"}, meters) or ""
    assert re.search("EMS declares the energy port Power, but it is exempt .*: it decides", exempt_fault)
    assert re.search("Meter declares the energy port Power, but it is a meter", DeclaredPorts.node_port_fault("Meter", "Power", {}, meters) or "")
    assert DeclaredPorts.node_port_fault("Tank", "Power", {"EMS": "it decides"}, meters) is None


# --- the graph model of the complete Sankey (roadmap/complete_energy_sankeys_spec.md §4, owner decision Q-J) ----


def house(
    metered_import_watt: Sequence[float] = (2400.0, 0.0, 0.0),
    metered_export_watt: Sequence[float] = (0.0, 1200.0, 1200.0),
    extra_components: Sequence[str] = (),
    through_the_manager: bool = True,
) -> EnergyBalanceReport:
    """A heat pump and a PV system whose electricity the meter reads; three 900 s steps.

    The heat pump takes 1.0, 0.2 and 0.0 kWh of electricity and 3, 0.6 and 0 kWh of ambient heat and gives their sum
    as space heat outdoors; the PV system turns 0.4, 0.5 and 0.3 kWh of sun into as much electricity. With
    ``through_the_manager`` the energy manager reads both and gives the meter one signed sum, as in the household
    twins, and sends the heat pump a decision; else the meter reads both devices itself. Per step the devices take
    0.6 kWh net, then give 0.3 and 0.3 kWh: the meter's defaults, in W, publish exactly that as import and export.
    """
    columns: List[Column] = [
        ("HeatPump", "ElectricityIn", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [1.0, 0.2, 0.0]),
        ("HeatPump", "AmbientIn", lt.Units.KWH, EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT), [3.0, 0.6, 0.0]),
        (
            "HeatPump",
            "HeatOut",
            lt.Units.KWH,
            EnergyPort(PRODUCTION, SH, environment=lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS),
            [4.0, 0.8, 0.0],
        ),
        ("PV", "SunIn", lt.Units.KWH, EnergyPort(CONSUMPTION, SOLAR), [0.4, 0.5, 0.3]),
        ("PV", "ElectricityOut", lt.Units.KWH, EnergyPort(PRODUCTION, ELECTRICITY), [0.4, 0.5, 0.3]),
        ("EMS", "GridBalance", lt.Units.WATT, None, [-2400.0, 1200.0, 1200.0]),
        ("EMS", "Decision", lt.Units.ANY, None, [0.0, 0.0, 0.0]),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, list(metered_import_watt)),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, list(metered_export_watt)),
    ]
    device_inputs = [
        wired_input("HeatPumpElectricity", "HeatPump", "ElectricityIn"),
        wired_input("PV", "PV", "ElectricityOut"),
    ]
    inputs = (
        {
            "EMS": device_inputs,
            "Meter": [wired_input("Production", "EMS", "GridBalance")],
            "HeatPump": [wired_input("Decision", "EMS", "Decision")],
        }
        if through_the_manager
        else {"Meter": device_inputs}
    )
    return report(
        columns, inputs=inputs, extra_components=extra_components, classes={"EMS": Manager, "Meter": Meter}
    )


@pytest.mark.base
@pytest.mark.parametrize("through_the_manager", [True, False])
def test_a_device_the_meter_reads_links_to_the_meter_also_through_an_exempt_controller(
    through_the_manager: bool,
) -> None:
    """Whether the meter reads the devices or the energy manager's sum of them, both devices link to the meter.

    The energy manager also sends the heat pump a decision; what a controller hands to anything but a meter is not
    the flow, so the heat pump is never its own peer.
    """
    balance_report = house(through_the_manager=through_the_manager)
    peers = {series.name: series.peer for series in balance_report.declared.all_series()}
    assert peers["HeatPump.ElectricityIn"] == peers["PV.ElectricityOut"] == Peer(PeerKind.METER, "Meter")
    assert peers["HeatPump.AmbientIn"].name == "ambient heat source" and peers["PV.SunIn"].name == "sun"
    assert not balance_report.meter_check.unmetered


@pytest.mark.base
def test_grid_import_and_export_are_what_the_meter_publishes_and_the_meter_node_closes(tmp_path: Path) -> None:
    """The meter publishes 0.6 kWh imported and 0.6 kWh exported; it is a node between the grid and the devices."""
    balance_report = house()
    overall = flows(balance_report.sankeys()["overall"])
    assert overall[("grid import", "Meter")] == pytest.approx(0.6)
    assert overall[("Meter", "grid export")] == pytest.approx(0.6)
    assert overall[("Meter", "HeatPump")] == pytest.approx(1.2)
    assert overall[("PV", "Meter")] == pytest.approx(1.2)
    assert overall[("sun", "PV")] == pytest.approx(1.2)
    assert ("Meter", "unaccounted") not in overall and ("unaccounted", "Meter") not in overall
    inflow = sum(value for (_, target), value in overall.items() if target == "Meter")
    outflow = sum(value for (source, _), value in overall.items() if source == "Meter")
    assert inflow == pytest.approx(outflow) == pytest.approx(1.8)
    kinds = {node["name"]: node["kind"] for node in balance_report.sankeys()["overall"]["nodes"]}
    assert kinds["Meter"] == "meter" and kinds["grid import"] == "boundary"

    written = json.loads(balance_report.write(str(tmp_path), with_html=False).read_text())
    assert written["schema"] == "hisim.energy_balance/6" and "buses" not in written
    assert written["statistics"] == {"loops": {}}
    (entry,) = written["meters"]
    assert entry["meter"] == "Meter" and entry["carrier"] == "electricity"
    assert entry["published_import_kwh"] == pytest.approx(0.6) and entry["published_export_kwh"] == pytest.approx(0.6)
    assert {(read["component"], read["role"]) for read in entry["reads"]} == {("HeatPump", "consumption"), ("PV", "production")}
    assert entry["verdict"] == "agrees" and entry["enforced"] and entry["failing_steps"] == 0
    assert entry["residual_kwh"] == pytest.approx(0.0, abs=1e-12)
    assert entry["largest_step_residual_kwh"] == pytest.approx(0.0, abs=1e-12)
    assert written["unmetered"] == {"enforced": True, "not_enforced_because": None, "ports": []}


@pytest.mark.base
def test_the_controllers_are_exempt_and_the_meter_is_a_node_never_undeclared(tmp_path: Path) -> None:
    """The energy manager is exempt and never drawn; the meter is drawn, neither exempt nor undeclared."""
    balance_report = house()
    fft.AfterRunRules.refuse(balance_report)
    report_path = balance_report.conclude(str(tmp_path), with_html=False)
    assert report_path is not None
    written = json.loads(report_path.read_text())
    assert written["verdict"] == "closes" and written["undeclared"] == []
    assert written["exempt"] == [
        {"component": "EMS", "class": "Manager", "reason": "an L2 controller coordinates devices, it moves no energy"}
    ]
    nodes = {node["name"] for node in json.loads((tmp_path / "energy_sankeys" / "energy_sankey.json").read_text())[
        "overall"]["nodes"]}
    assert "Meter" in nodes and not {"EMS", "undeclared: EMS", "undeclared: Meter"} & nodes


@pytest.mark.base
def test_a_meter_that_publishes_other_than_it_reads_has_an_unaccounted_flow_and_fails_the_run() -> None:
    """The meter publishes 1 kWh imported in step 0 where its devices take 0.6 kWh net: 0.4 kWh is unaccounted.

    The grid import drawn is what the meter publishes, 1 kWh, never a value derived from the devices.
    """
    balance_report = house(metered_import_watt=(4000.0, 0.0, 0.0))
    (meter,) = balance_report.meter_check.balances
    assert not meter.agrees and meter.enforced and meter.worst_step == 0
    assert meter.residual_per_step == pytest.approx([0.4, 0.0, 0.0])
    overall = flows(balance_report.sankeys()["overall"])
    assert overall[("grid import", "Meter")] == pytest.approx(1.0)
    assert overall[("Meter", "unaccounted")] == pytest.approx(0.4)
    with pytest.raises(EnergyBalanceError) as raised:
        fft.AfterRunRules.refuse(balance_report)
    assert (
        "meter Meter publishes 1 kWh of electricity imported and 0.6 kWh exported, the ports it reads take 1.2 kWh "
        "and give 1.2 kWh: residual 0.4 kWh; 1 steps beyond tolerance, worst step 0 (2021-01-01T00:00:00)"
    ) in str(raised.value)


@pytest.mark.base
def test_a_meter_gap_within_the_tolerance_is_listed_but_not_drawn(tmp_path: Path) -> None:
    """0.1 Wh more import than the devices take in a step of about 1 kWh is within 0.1 %: no red link, but reported."""
    balance_report = house(metered_import_watt=(2400.4, 0.0, 0.0))
    (meter,) = balance_report.meter_check.balances
    assert meter.agrees and meter.residual == pytest.approx(1e-4)
    overall = flows(balance_report.sankeys()["overall"])
    assert ("Meter", "unaccounted") not in overall and "unaccounted" not in {node for edge in overall for node in edge}
    written = json.loads(balance_report.write(str(tmp_path), with_html=False).read_text())
    (entry,) = written["meters"]
    assert entry["residual_kwh"] == pytest.approx(1e-4) and entry["largest_step_residual_kwh"] == pytest.approx(1e-4)


@pytest.mark.base
def test_a_meter_that_publishes_other_than_it_reads_is_reported_while_a_component_is_undeclared(
    tmp_path: Path,
) -> None:
    """With the occupancy undeclared, the meter may read flows no port declares: the gap is reported, not failed."""
    balance_report = house(metered_import_watt=(4000.0, 0.0, 0.0), extra_components=["Occupancy"])
    fft.AfterRunRules.refuse(balance_report)
    report_path = balance_report.conclude(str(tmp_path), with_html=False)
    assert report_path is not None
    (entry,) = json.loads(report_path.read_text())["meters"]
    assert entry["verdict"] == "does_not_agree" and not entry["enforced"]
    assert entry["not_enforced_because"] == (
        "1 components are undeclared, so the meter may read flows no port declares"
    )
    assert entry["worst_step"]["index"] == 0 and entry["worst_step"]["residual_kwh"] == pytest.approx(0.4)
    assert entry["largest_step_residual_kwh"] == pytest.approx(0.4)
    assert flows(balance_report.sankeys()["overall"])[("Meter", "unaccounted")] == pytest.approx(0.4)


def boiler(metered: bool, extra_components: Sequence[str] = ()) -> EnergyBalanceReport:
    """A boiler burning 1 kWh of gas in one step, its gas port read by a gas meter when ``metered``, else by nobody."""
    columns: List[Column] = [
        ("Boiler", "GasIn", lt.Units.KWH, EnergyPort(CONSUMPTION, GAS), [1.0]),
        ("Boiler", "FlueLoss", lt.Units.KWH, EnergyPort(LOSS, GAS), [0.1]),
        ("Boiler", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH, environment=lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS), [0.9]),
        ("GasMeter", "GasFromGrid", lt.Units.KWH, None, [1.0]),
    ]
    inputs = {"GasMeter": [wired_input("Gas", "Boiler", "GasIn")]} if metered else {}
    return report(
        columns,
        inputs=inputs,
        extra_components=extra_components,
        classes={"GasMeter": GasMeter if metered else SilentMeter},
    )


@pytest.mark.base
def test_a_fuel_port_its_gas_meter_reads_comes_from_the_supply_through_the_meter() -> None:
    """The gas comes from natural gas supply through GasMeter to the boiler: the meter is its peer and closes."""
    balance_report = boiler(metered=True)
    overall = flows(balance_report.sankeys()["overall"])
    assert overall == {
        ("natural gas supply", "GasMeter"): pytest.approx(1.0),
        ("GasMeter", "Boiler"): pytest.approx(1.0),
        ("Boiler", "Boiler · FlueLoss"): pytest.approx(0.1),
        ("Boiler · FlueLoss", "heat loss to outdoors"): pytest.approx(0.1),
        ("Boiler", "heat loss to outdoors"): pytest.approx(0.9),
    }
    (meter,) = balance_report.meter_check.balances
    assert meter.agrees and meter.carrier == GAS
    assert not balance_report.meter_check.unmetered


@pytest.mark.base
def test_a_bought_carrier_port_no_meter_reads_is_unmetered_reported_then_failing(tmp_path: Path) -> None:
    """Without a meter the gas comes straight from its supply: reported while a component is undeclared, else fails.

    A meter that declares no metered exchange counts nothing the balance can check: it is exempt, never a peer.
    """
    balance_report = boiler(metered=False, extra_components=["Occupancy"])
    assert flows(balance_report.sankeys()["overall"])[("natural gas supply", "Boiler")] == pytest.approx(1.0)
    fft.AfterRunRules.refuse(balance_report)
    report_path = balance_report.conclude(str(tmp_path), with_html=False)
    assert report_path is not None
    written = json.loads(report_path.read_text())
    assert written["unmetered"] == {
        "enforced": False,
        "not_enforced_because": "1 components are undeclared, so the wiring is not complete yet",
        "ports": [
            {
                "component": "Boiler",
                "output": "GasIn",
                "role": "consumption",
                "carrier": "natural_gas",
                "peer": "natural gas supply",
                "peer_kind": "boundary",
                "total_kwh": 1.0,
            }
        ],
    }
    assert written["exempt"] == [
        {
            "component": "GasMeter",
            "class": "SilentMeter",
            "reason": "a meter that declares no metered exchange publishes nothing the balance can check",
        }
    ]

    with pytest.raises(EnergyBalanceError, match=r"port Boiler.GasIn \(consumption, natural_gas, 1 kWh\) passes no meter"):
        fft.AfterRunRules.refuse(boiler(metered=False))


@pytest.mark.base
def test_an_electricity_port_nothing_reads_is_unlinked_and_unmetered() -> None:
    """No junction absorbs it: a pump whose electricity no meter and no component reads goes to ``unlinked``."""
    balance_report = report([("Pump", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [0.1])])
    (series,) = balance_report.declared.unlinked()
    assert series.name == "Pump.Power"
    assert [port.name for port in balance_report.meter_check.unmetered] == ["Pump.Power"]
    assert flows(balance_report.sankeys()["overall"])[("unlinked", "Pump")] == pytest.approx(0.1)


@pytest.mark.base
def test_a_meter_is_the_peer_only_of_the_carrier_it_meters() -> None:
    """A gas meter reading a pump's electricity is no peer of it: the electricity stays unlinked and unmetered."""
    balance_report = report(
        [
            ("Pump", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [0.1]),
            ("GasMeter", "GasFromGrid", lt.Units.KWH, None, [0.0]),
        ],
        inputs={"GasMeter": [wired_input("Gas", "Pump", "Power")]},
        classes={"GasMeter": GasMeter},
    )
    (series,) = balance_report.declared.all_series()
    assert series.peer == Peer.unlinked()
    assert [port.name for port in balance_report.meter_check.unmetered] == ["Pump.Power"]


def car(wired: bool) -> EnergyBalanceReport:
    """A car battery the meter reads charging 2 kWh in one 900 s step, discharging 0.5 kWh into its car.

    The battery loses 0.1 kWh and stores 1.4 kWh; the car turns the 0.5 kWh into driving. The discharge is vehicle
    electricity, a carrier no meter reads (owner decision Q-K of the complete Sankey spec). With ``wired`` the car reads
    the discharge through an input carrying its consumption port, as the car twin does; else nothing connects the two.
    """
    vehicle_electricity = lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY
    columns: List[Column] = [
        ("CarBattery", "ChargingIn", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [2.0]),
        ("CarBattery", "DischargeOut", lt.Units.KWH, EnergyPort(PRODUCTION, vehicle_electricity), [0.5]),
        ("CarBattery", "Loss", lt.Units.KWH, EnergyPort(LOSS, ELECTRICITY), [0.1]),
        ("CarBattery", "Stored", lt.Units.KWH, EnergyPort(STORED, ELECTRICITY), [1.4]),
        (
            "Car",
            "Driving",
            lt.Units.KWH,
            EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.DRIVING, environment=lt.EnvironmentNode.DRIVING),
            [0.5],
        ),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [8000.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "Meter": [wired_input("Charging", "CarBattery", "ChargingIn")],
        "Car": [
            wired_input(
                "FromBattery",
                "CarBattery" if wired else None,
                "DischargeOut" if wired else None,
                EnergyPort(CONSUMPTION, vehicle_electricity),
            )
        ],
    }
    return report(columns, inputs=inputs, classes={"Meter": Meter})


@pytest.mark.base
def test_a_car_battery_discharging_into_its_car_passes_no_meter_and_the_meter_reads_only_its_charging() -> None:
    """Grid import to the meter, the meter to the car battery, the battery straight to the car, the car to driving.

    Catches the car's vehicle electricity linked to the meter (the meter would read 2.5 kWh where it publishes 2 kWh)
    or listed as unmetered, and a car input port that does not find the battery it reads.
    """
    balance_report = car(wired=True)
    peers = {series.name: series.peer for series in balance_report.declared.all_series()}
    assert peers["CarBattery.ChargingIn"] == Peer.meter("Meter")
    assert peers["CarBattery.DischargeOut"] == Peer(PeerKind.COMPONENT, "Car")
    assert peers["Car.FromBattery"] == Peer(PeerKind.COMPONENT, "CarBattery")
    assert peers["Car.Driving"] == Peer(PeerKind.BOUNDARY, "driving")
    assert balance_report.declared.paired_links() == {("CarBattery", "Car", "vehicle_electricity"): (0.5, 0.5)}
    (meter,) = balance_report.meter_check.balances
    assert meter.agrees and meter.residual == pytest.approx(0.0, abs=1e-12)
    assert not balance_report.meter_check.unmetered and not balance_report.declared.unlinked()
    overall = flows(balance_report.sankeys()["overall"])
    assert overall[("grid import", "Meter")] == pytest.approx(2.0)
    assert overall[("Meter", "CarBattery")] == pytest.approx(2.0)
    assert overall[("CarBattery", "Car")] == pytest.approx(0.5)
    assert overall[("Car", "driving")] == pytest.approx(0.5)


@pytest.mark.base
def test_a_car_battery_whose_car_does_not_read_it_leaves_its_discharge_unlinked_not_unmetered() -> None:
    """A car nobody connects to its battery: the discharge has no peer and is reported unlinked; the car books nothing.

    Catches vehicle electricity that silently takes a boundary node or the meter when its car is missing.
    """
    balance_report = car(wired=False)
    assert [series.name for series in balance_report.declared.unlinked()] == ["CarBattery.DischargeOut"]
    assert "Car.FromBattery" not in {series.name for series in balance_report.declared.all_series()}
    assert not balance_report.meter_check.unmetered


@pytest.mark.base
def test_a_heat_port_whose_only_reader_is_exempt_is_unlinked_and_reported(tmp_path: Path) -> None:
    """Only a helper reads the boiler's flow: the heat has no peer; the report lists the port as unlinked, and only a demo passes."""
    columns: List[Column] = [
        ("Boiler", "AmbientIn", lt.Units.KWH, EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT), [1.0]),
        ("Boiler", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [1.0]),
        ("Boiler", "Flow", lt.Units.KG_PER_SEC, None, [0.1]),
    ]
    balance_report = report(
        columns,
        inputs={"Sum": [wired_input("HeatOut", "Boiler", "HeatOut")]},
        extra_components=["Sum"],
        classes={"Sum": Helper},
    )
    with pytest.raises(EnergyBalanceError, match=r"AR-09 port-linked: the energy port Boiler\.HeatOut"):
        fft.AfterRunRules.refuse(balance_report)
    fft.AfterRunRules.refuse(balance_report, SetupKind.DEMO)
    report_path = balance_report.conclude(str(tmp_path), with_html=False)
    assert report_path is not None
    written = json.loads(report_path.read_text())
    assert written["unlinked"] == [
        {"component": "Boiler", "output": "HeatOut", "role": "production", "carrier": "space_heating_heat", "total_kwh": 1.0}
    ]
    assert written["exempt"] == [
        {"component": "Sum", "class": "Helper", "reason": "it sums two inputs, which moves no energy"}
    ]
    kinds = {node["name"]: node["kind"] for node in balance_report.sankeys()["overall"]["nodes"]}
    assert kinds["unlinked"] == "unlinked" and kinds["ambient heat source"] == "boundary"


@pytest.mark.base
@pytest.mark.parametrize(
    ("name", "kind", "refusal"), [("EMS", Manager, "it is exempt"), ("Meter", Meter, "it is a meter")]
)
def test_an_exempt_component_or_a_meter_that_declares_a_port_is_refused(name: str, kind: type, refusal: str) -> None:
    """A controller or a meter moves no energy of its own: one that declares an energy port contradicts its kind."""
    with pytest.raises(ValueError, match=f"{name} declares the energy port Power, but {refusal}"):
        fft.AfterRunRules.refuse(report([(name, "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [1.0])], classes={name: kind}))


@pytest.mark.base
def test_each_carrier_is_a_filter_of_the_one_connected_graph() -> None:
    """``overall`` holds every edge; the electricity view only the meter's and the metered ports' edges."""
    diagrams = house().sankeys()
    overall = flows(diagrams["overall"])
    electricity = flows(diagrams["electricity"])
    assert set(electricity) == {
        ("grid import", "Meter"),
        ("Meter", "grid export"),
        ("Meter", "HeatPump"),
        ("PV", "Meter"),
    }
    assert set(electricity) < set(overall)
    assert set(diagrams) == {"overall", "electricity", "ambient_heat", "solar", "space_heating_heat"}
    assert {link["kind"] for link in diagrams["electricity"]["links"]} == {"meter_boundary", "metered"}


@pytest.mark.base
@pytest.mark.parametrize(
    "input_name",
    ("Input_PV_HeatToHeatedZoneInWatt_0", "HeatToHeatedZoneInWattFromPV"),
)
def test_a_link_into_a_dynamic_input_carries_the_source_output_port(input_name: str) -> None:
    """The receiver's dynamic input names the link; its source output's port is carried alongside it for display."""
    room_heat = lt.EnergyBalanceCarrier.ROOM_HEAT
    balance_report = report(
        [("PV", "HeatToHeatedZoneInWatt", lt.Units.KWH, EnergyPort(PRODUCTION, room_heat), [5.7])],
        inputs={"Building": [wired_input(input_name, "PV", "HeatToHeatedZoneInWatt", EnergyPort(CONSUMPTION, room_heat))]},
        extra_components=["Building"],
    )
    (link,) = [link for link in balance_report.sankeys()["overall"]["links"] if link["label"] == f"Building.{input_name}"]
    assert link["source_label"] == "PV.HeatToHeatedZoneInWatt"


@pytest.mark.base
def test_links_are_coloured_by_carrier_and_every_carrier_has_a_colour() -> None:
    """Okabe-Ito blue for electricity, grey for a converter's residual, which has no carrier."""
    assert SankeyDiagram.link_colour("electricity") == "rgba(0,114,178,0.45)"
    assert SankeyDiagram.link_colour(None) == "rgba(153,153,153,0.45)"
    assert set(SankeyDiagram.CARRIER_COLOURS) == set(lt.EnergyBalanceCarrier)


# --- the loop statistics of schema 6 ------------------------------------------------------------------------------


@pytest.mark.base
def test_the_report_pins_schema_six_and_every_loop_statistic_key(tmp_path: Path) -> None:
    """A hand-built loop reports all thirteen keys, the weighted numbers and the hours above its 35 °C limit.

    Two flowing steps lie above the limit and one below it, so a reversed comparison would report 0.25 h, not 0.5 h.
    """
    balance_report = loop_report(
        [0.0, 0.1, 0.3, 0.1],
        [20.0, 40.0, 50.0, 30.0],
        [15.0, 30.0, 40.0, 25.0],
        design_supply_temperature_in_celsius=35.0,
    )
    written = json.loads(balance_report.write(str(tmp_path), with_html=False).read_text())
    assert written["schema"] == "hisim.energy_balance/6"
    loops = written["statistics"]["loops"]
    assert set(loops) == {"loop Boiler.Flow"}
    entry = loops["loop Boiler.Flow"]
    assert set(entry) == {
        "supplier",
        "receiver",
        "carrier",
        "columns",
        "steps_with_flow",
        "hours_with_flow",
        "supply_mean_flow_weighted_in_celsius",
        "return_mean_flow_weighted_in_celsius",
        "supply_p99_flow_weighted_in_celsius",
        "supply_mean_time_average_in_celsius",
        "design_supply_limit_in_celsius",
        "design_limit_source",
        "hours_above_design_supply",
    }
    assert (entry["supplier"], entry["receiver"], entry["carrier"]) == ("Boiler", "Tank", "space_heating_heat")
    assert entry["columns"] == {
        "mass_flow": "Boiler.Flow",
        "supply_temperature": "Boiler.Supply",
        "return_temperature": "Tank.Return",
    }
    assert entry["steps_with_flow"] == 3 and entry["hours_with_flow"] == pytest.approx(0.75)
    assert entry["supply_mean_flow_weighted_in_celsius"] == pytest.approx(22.0 / 0.5)
    assert entry["return_mean_flow_weighted_in_celsius"] == pytest.approx(17.5 / 0.5)
    assert entry["supply_p99_flow_weighted_in_celsius"] == pytest.approx(40.0 + (0.99 - 0.4) / 0.6 * 10.0)
    assert entry["supply_mean_time_average_in_celsius"] == pytest.approx(35.0)
    assert entry["design_supply_limit_in_celsius"] == 35.0
    assert entry["design_limit_source"] == "EmitterDesign.at(FLOORHEATING, 35.0, 28.0)"
    assert entry["hours_above_design_supply"] == pytest.approx(0.5)


@pytest.mark.base
def test_a_loop_without_a_design_limit_has_none_of_the_limit_keys() -> None:
    """A loop whose receiving end names no emitter gets none of the three limit keys."""
    balance_report = loop_report([0.1, 0.0], [40.0, 20.0], [30.0, 10.0])
    entry = balance_report.report()["statistics"]["loops"]["loop Boiler.Flow"]
    assert not {"design_supply_limit_in_celsius", "design_limit_source", "hours_above_design_supply"} & set(entry)


@pytest.mark.base
def test_a_loop_without_flow_has_zero_steps_and_null_temperatures_in_the_report() -> None:
    """An idle loop reports no water temperature instead of a plain mean of its idle supply column."""
    balance_report = loop_report([0.0, 0.0], [20.0, 20.0], [15.0, 15.0])
    entry = balance_report.report()["statistics"]["loops"]["loop Boiler.Flow"]
    assert entry["steps_with_flow"] == 0 and entry["hours_with_flow"] == 0.0
    for name in (
        "supply_mean_flow_weighted_in_celsius",
        "return_mean_flow_weighted_in_celsius",
        "supply_p99_flow_weighted_in_celsius",
        "supply_mean_time_average_in_celsius",
    ):
        assert entry[name] is None


class LoopRecords:
    """Hand-built inputs of :meth:`DeclaredPorts.resolved_loop_records`: one boiler-to-tank loop and its two ends."""

    #: The loop's three outputs: the boiler's flow and supply, the tank's return.
    COLUMNS: ClassVar[LoopColumns] = LoopColumns(("Boiler", "Flow"), ("Boiler", "Supply"), ("Tank", "Return"))
    #: The key the balance keeps a loop's values under: its columns and its fluid's specific heat, in J/(kg K).
    KEY: ClassVar[Tuple[LoopColumns, float]] = (COLUMNS, LoopFluid.WATER.specific_heat_j_per_kg_k)
    #: The receiving end's design supply limit, in °C, and its source.
    LIMIT: ClassVar[Tuple[float, str]] = (35.0, "EmitterDesign.at(FLOORHEATING, 35.0, 28.0)")

    @classmethod
    def boiler_end(cls) -> cp.FluidLoopPortSet:
        """The boiler's supplying end, which declares no limit."""
        loop = FluidLoop("space_heating", carrier=SH, fluid=LoopFluid.WATER, supplies=True, may_cool=False, pumps=True)
        return loop_end(
            "Boiler", loop, {LoopQuantity.FLOW_OUT: "Flow", LoopQuantity.TEMPERATURE_OUT: "Supply", LoopQuantity.TEMPERATURE_IN: "Return"}
        )

    @classmethod
    def tank_end(cls) -> cp.FluidLoopPortSet:
        """The tank's receiving end, which declares the limit."""
        loop = FluidLoop(
            "generator",
            carrier=SH,
            fluid=LoopFluid.WATER,
            supplies=False,
            may_cool=False,
            pumps=False,
            design_supply_temperature_in_celsius=cls.LIMIT[0],
            design_limit_source=cls.LIMIT[1],
        )
        return loop_end(
            "Tank", loop, {LoopQuantity.FLOW_IN: "Flow", LoopQuantity.TEMPERATURE_IN: "Supply", LoopQuantity.TEMPERATURE_OUT: "Return"}
        )

    @classmethod
    def records(
        cls, ends: List[Tuple[str, cp.FluidLoopPortSet, Optional[str]]], with_limit: bool
    ) -> List[Any]:
        """The records of the loop with these booked ends, with or without the receiving end's declared limit."""
        values = (np.array([0.1, 0.0]), np.array([40.0, 20.0]), np.array([30.0, 15.0]))
        return DeclaredPorts.resolved_loop_records(
            {cls.KEY: np.array([0.5, 0.0])},
            {cls.KEY: values},
            {cls.KEY: ends},
            {cls.COLUMNS.key: cls.LIMIT} if with_limit else {},
        )


@pytest.mark.base
@pytest.mark.parametrize(
    ("booked", "with_limit", "supplier", "receiver"),
    [
        ("both", True, "Boiler", "Tank"),
        ("supplier with a peer", True, "Boiler", "Tank"),
        ("supplier without a peer", False, "Boiler", "unlinked"),
        ("receiver", True, "Boiler", "Tank"),
    ],
)
def test_a_resolved_loop_record_names_both_ends_and_takes_the_limit_declared_at_the_receiving_end(
    booked: str, with_limit: bool, supplier: str, receiver: str
) -> None:
    """Catches a record that names an unbooked end "unlinked" although the wiring knows it, or loses its limit.

    The supplier alone is the boiler house without a buffer: the distribution system books no ports, but the wiring
    names it as the boiler's peer and its declared limit reaches the record. A supplier with no peer has no receiver.
    """
    ends: Dict[str, List[Tuple[str, cp.FluidLoopPortSet, Optional[str]]]] = {
        "both": [("Boiler", LoopRecords.boiler_end(), "Tank"), ("Tank", LoopRecords.tank_end(), "Boiler")],
        "supplier with a peer": [("Boiler", LoopRecords.boiler_end(), "Tank")],
        "supplier without a peer": [("Boiler", LoopRecords.boiler_end(), None)],
        "receiver": [("Tank", LoopRecords.tank_end(), "Boiler")],
    }
    records = LoopRecords.records(ends[booked], with_limit)
    assert len(records) == 1
    record = records[0]
    assert (record.supplier, record.receiver, record.carrier) == (supplier, receiver, "space_heating_heat")
    assert record.columns == LoopRecords.COLUMNS
    assert record.mass_flow_in_kg_per_second.tolist() == [0.1, 0.0]
    expected_limit = LoopRecords.LIMIT if with_limit else (None, None)
    assert (record.design_supply_temperature_in_celsius, record.design_limit_source) == expected_limit


@pytest.mark.base
def test_a_loop_whose_heat_was_refused_gets_no_record() -> None:
    """A loop with a negative flow has no heat, so its statistics cannot be computed and it is left out."""
    records = DeclaredPorts.resolved_loop_records(
        {LoopRecords.KEY: None},
        {LoopRecords.KEY: (np.array([-0.1]), np.array([40.0]), np.array([30.0]))},
        {LoopRecords.KEY: [("Boiler", LoopRecords.boiler_end(), "Tank")]},
        {LoopRecords.COLUMNS.key: LoopRecords.LIMIT},
    )
    assert not records


@pytest.mark.base
def test_the_design_limit_reaches_the_report_when_the_receiving_end_books_no_ports() -> None:
    """Catches a limit read only from the booked ends: a distribution system without a buffer books none (hisim-pnw7).

    The tank stand-in declares its end through ``port_sets`` but books none in the balance, as the distribution system
    without a buffer does; the boiler's end alone resolves the loop, and the tank's declared limit is still reported.
    """
    balance_report = loop_report(
        [0.1, 0.1], [40.0, 30.0], [30.0, 25.0], design_supply_temperature_in_celsius=35.0, receiver_books_ports=False
    )
    entry = balance_report.report()["statistics"]["loops"]["loop Boiler.Flow"]
    assert (entry["supplier"], entry["receiver"]) == ("Boiler", "Tank")
    assert entry["design_supply_limit_in_celsius"] == 35.0
    assert entry["design_limit_source"] == "EmitterDesign.at(FLOORHEATING, 35.0, 28.0)"
    assert entry["hours_above_design_supply"] == pytest.approx(0.25)

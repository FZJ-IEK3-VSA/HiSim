"""The energy-port contract: what a channel of a component is in that component's energy balance (hisim-energy-sankeys-9uoo.1).

A channel that carries energy states it with an :class:`EnergyPort`, passed to
:meth:`hisim.component.Component.add_output` or :meth:`hisim.component.Component.add_input` as ``energy_port=``: its
role in the balance (:class:`~hisim.loadtypes.EnergyRole`) and its carrier
(:class:`~hisim.loadtypes.EnergyBalanceCarrier`). The balance check and the Sankeys in
:mod:`hisim.postprocessing.energy_balance` read nothing else. The check runs in every simulation and fails
the run on a balance that does not close; a component whose channels declare no port and
which states no reason for it is *undeclared*, which fails every run but a demo's.

A port names no other component; the other side is found from the wiring (complete Sankey spec, §4.3, and §3.7 of
``roadmap/fluid_loops_spec.md``, decision D9):

* ``environment`` names a boundary node; the port then names no component.
* An *input port* books the energy that arrives on its input: its series is the column of the output connected to
  the input, and its peer is that output's component. For example, a building that reads a distribution system's
  heat through an input carrying ``EnergyPort(CONSUMPTION, SPACE_HEATING_HEAT)`` books that heat from the
  distribution system. An input port is a ``CONSUMPTION`` or ``PRODUCTION`` port of a carrier no meter counts, or of
  a fuel the input reads as a mass flow from the component that hands it over (:meth:`EnergyPort.check_fits_an_input`);
  an optional input port that is not connected moves nothing and is left out.
* An *output port* that is read through an input carrying a port it pairs with (:meth:`EnergyPort.pairs_with`: the
  same carrier, the other of ``CONSUMPTION`` and ``PRODUCTION``) has that reader as its peer. Otherwise a
  ``PRODUCTION`` port's peer is the component that reads its output (the building reads the heat a distribution
  system delivers).
* A controller is never a peer: it decides, it moves no energy (owner decision D1). Such a component is *exempt*
  (:attr:`hisim.component.Component.ENERGY_PORTS_EXEMPT_BECAUSE`) and the wiring skips it.
* A meter is a node (owner decision Q-J, 2026-10-20): a component that declares what it meters
  (:meth:`hisim.component.Component.metered_exchanges`) stands between the boundary and the devices whose flows it
  reads. A *metered* port (:attr:`EnergyPort.is_metered`: the ``CONSUMPTION`` or ``PRODUCTION`` port of electricity
  or of a bought carrier, but not of a car's diesel, which is bought past the meters,
  :attr:`EnergyPort.BOUGHT_PAST_THE_METERS`) is an output port; it watches its own output, whatever its role, and its
  peer is the component that reads it: a meter of its carrier, or a component that moves energy. The wiring is traced
  through exempt components to the first meter, so a heat pump whose electricity the energy manager reads and passes on
  summed to the electricity meter links to that meter. There is no derived junction: what the meter publishes is
  checked against what it reads, never assumed.
* A port that finds no peer takes its carrier's boundary default (:meth:`EnergyPort.default_boundary`): a bought
  carrier's ``CONSUMPTION`` port that carrier's supply node ("natural gas supply"; a car's vehicle diesel, which no
  meter counts, "diesel supply"), ambient heat and the sun their
  nodes, a ``LOSS`` port of sunlight ``UNCONVERTED_SUNLIGHT`` and every other ``LOSS`` port ``HEAT_LOSS_TO_OUTDOORS``
  (owner decision D-e of ``roadmap/device_location_spec.md``). Electricity and heat have no default; such a port is *unlinked*. A
  metered port whose peer is no meter and no component is *unmetered*, which the balance reports.

A transfer between two components that both declare ports is booked by both: the sender's ``PRODUCTION`` port whose
peer is the receiver, and the receiver's ``CONSUMPTION`` port of the same carrier whose peer is the sender. The check
compares the two totals and fails the run when they disagree beyond its tolerance, and when only one side books
the transfer (owner, 2026-10-02: always fail hard). A one-sided booking is allowed only toward a component that
declares no ports at all, a meter, a boundary node or nobody. A transfer on one wire, the sender's output port read
through the receiver's input port, resolves to one column at both ends and so agrees by construction; the check
still proves each side's own balance.

A power output (W, kW) is converted to energy with the timestep, an energy output (Wh, kWh, kWh per timestep, J,
kJ) is taken per step as it is; any other unit is refused when the output is declared
(:meth:`EnergyPort.validate_unit`), except a fuel's mass flow.

Ports on mass-flow channels
---------------------------

A fuel that one component hands to another travels as a mass flow in kg/s: an electrolyzer publishes the hydrogen it
produces, a tank reads it. Its energy port sits on that channel (owner decision of 2026-10-28 on bead
hisim-hydrogen-transfer-links-m4tx): the balance converts the kilograms with the carrier's lower heating value, which
:class:`hisim.physics_constants.PhysicsConfig` states once per fuel (:meth:`EnergyPort.lower_heating_value_in_joule_per_kg`).
The input that reads the flow carries the paired port, so the transfer links and is checked through the wire that
carries the fuel, as electricity or heat is. A metered carrier is otherwise booked on the output a meter reads; a fuel
handed over between two components passes no meter, so its input port is allowed on a mass flow and nowhere else. The
fuels with a stated heating value are :attr:`EnergyPort.MASS_FLOW_FUELS`: hydrogen, natural gas, heating oil, pellets
and wood chips. Another fuel joins with an entry in ``PhysicsConfig`` that gives its heating value per kilogram and names
its source, and a line in that mapping; diesel has a value per litre only, so a car's diesel is booked on an output in W.
For example, ``EnergyPort(PRODUCTION, HYDROGEN)`` on an output of 1e-3 kg/s counts 119.96 kW
of hydrogen, 29.99 kWh in a step of 900 s.

Fluid loops
-----------

A water loop carries no energy output: each of its members reads the fluid arriving and publishes the fluid
leaving, each as a mass flow and a temperature, and the loop's heat is derived from them, ``m c (T_out - T_in) dt``.
A component says which of its channels belong to a loop with a tag on the channel itself, passed to ``add_input`` or
``add_output`` as ``fluid_loop=`` (:class:`FluidLoopChannel`): which of the component's loops (:class:`FluidLoop`)
and which quantity (:class:`LoopQuantity`). The component's tagged channels, grouped by loop, are its *port sets*
(:meth:`hisim.component.Component.port_sets`): the four channels of the fluid and, where the component tags one, the
output with the heat it books on the loop. Nothing else declares a loop (D8 of ``roadmap/fluid_loops_spec.md``).
Each :class:`FluidLoop` states the facts the wiring cannot tell: the heat the loop carries while it heats
(``carrier``), its fluid (``fluid``, which gives ``c``), whether this member supplies the loop (``supplies``, its
generator end), whether it pumps it (``pumps``) and whether it lets heat go back to the supplier (``may_cool``). The member that
pumps publishes the flow it moves; every other member passes the flow it reads on unchanged, so
the flow that returns to the pump owner is the flow it sent. For example, a buffer reads its generator's flow and
supply, publishes the return and passes the flow back::

    self.generator_loop = FluidLoop(
        "generator", carrier=lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT, fluid=LoopFluid.WATER,
        supplies=False, may_cool=True, pumps=False,
    )
    self.add_input(..., lt.Units.KG_PER_SEC, True, fluid_loop=self.generator_loop.flow_in)
    self.add_output(..., lt.Units.KG_PER_SEC, ..., fluid_loop=self.generator_loop.flow_out)

The build walks the wiring from port set to port set and finds every loop (:mod:`hisim.fluid_loops`): each loop
closes, each port set is wired whole or not at all, its members agree on carrier and fluid, and exactly one member
pumps it; the loop's id is its pump owner's ``component.loop``.

The balance check (:mod:`hisim.postprocessing.energy_balance.ports`) follows each tagged input to the output
connected to it, so both members of a loop resolve to the same flow and the same two temperatures, derives the
loop's heat once from them and books it by the supplier's sign (§3.4 of the spec): in a step in which the supplier
heats the water, the loop's ``carrier`` goes from the supplier to the other member; in a step in which it cools the
water, ``COOLING`` goes from the other member to the supplier. The rules it applies:

* A loop names no peer. The two members come from the wiring: the component that reads a member's mass-flow output
  is its other member, and the owner of the flow a member reads is its other member. A flow nobody reads (a boiler
  whose distribution system pumps a flow of its own) has as its other member the component that publishes or reads
  the loop's temperatures.
* **One reader.** A mass-flow output read by more than one component that tags a loop on it fails the run: one flow
  cannot deliver its heat twice, and a split is a valve component with one loop per branch.
* **Every member or none.** A loop whose one member tags it while the other member, a component that declares
  ports, does not tag the same loop fails the run. A loop whose other member declares no ports at all is drawn to
  that member as undeclared, as for an :class:`EnergyPort`.
* **Exactly one supplier.** Of the two members of a loop exactly one states ``supplies=True``.
* **An idle member.** A member whose mass flow it reads through an input that is not connected moves no water in
  this run and is left out, as a storage's second generator loop without a second generator is. A member that
  pumps water into a loop whose other quantities it cannot read fails the run.

The rules that need no value of the run fail it right after the build, before it simulates (the energy-port rules
of ``hisim/setup_rules/energy_ports.py``, ``EP-01`` to ``EP-03``), together with two rules of the
:class:`EnergyPort` wiring: rule (a) of the owner's decision of 2026-10-02, a ``PRODUCTION`` port that is not metered
and is read by more than one component that declares ports is refused unless exactly one reader tags the reading
input with a port it pairs with; an input port must pair with the port of the output it reads, if that output
declares one; and an output releasing heat into the heated zone (:attr:`EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE`)
needs a component that reads it, since that heat has no boundary node to go to (owner decision D-h of
``roadmap/device_location_spec.md``; the rule ``EP-06``, which a demo and a plant waive).

:class:`EnergyPort` stays for everything a loop does not carry: fuel, electricity, ambient heat and solar, and heat
that leaves a component other than on a loop (a tank's tap, a distribution system's heat to the building).

The plain data types live in :mod:`hisim.contracts.energy_ports`, so that the post-processing can read them without the component
layer. This module hands them on, and components import them from here.
"""

from __future__ import annotations

from hisim.contracts.energy_ports import EnergyPort, FluidLoop, FluidLoopChannel, FluidLoopError, LoopFluid, LoopQuantity, MeteredExchange, StatisticTag

__all__ = [
    "EnergyPort",
    "FluidLoop",
    "FluidLoopChannel",
    "FluidLoopError",
    "LoopFluid",
    "LoopQuantity",
    "MeteredExchange",
    "StatisticTag",
]

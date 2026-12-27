"""Energy balances per component and one connected Sankey graph of the house, from the declared energy ports.

Epic hisim-energy-sankeys-9uoo; the graph model is ``roadmap/complete_energy_sankeys_spec.md`` §4. ``ports`` reads
the declared ports and the meters of a run and finds each port's peer through the wiring: a meter that reads it,
also through the exempt controllers, or a component that moves energy, else the port's carrier default; ``check``
computes each component's balance and each link between declared components (both sides must book it); ``meters``
computes per step whether each meter publishes what it reads from the declared ports linked to it, and which
metered ports pass no meter; ``statistics`` computes each resolved fluid loop's flow-weighted supply and return
temperatures and its hours above the emitters' design supply, and the statistics of the outputs the components
tagged (a generator's full-load hours, a battery's cycles, a tank's temperatures); ``sankey`` draws the yearly flows as one connected
graph with one filter per carrier, and makes each view readable for its HTML (solar losses netted in ``overall``,
small nodes merged, one-line labels); ``export`` writes the report and the Sankeys into the result directory. The
balance is computed in every simulation, and the setup rules after the run (``hisim/setup_rules/results.py``,
``hisim/setup_rules/meters.py``) fail the run with :class:`~hisim.setup_rules.results.EnergyBalanceError` when it
does not hold; :class:`~hisim.postprocessingoptions.PostProcessingOptions` ``EXPORT_ENERGY_BALANCE`` only writes the files.

Coverage: the heat generators, the electricity devices and the occupancy declare their ports, the meters their
published exchanges; the water storages and the heat distribution system tag their water circuits as fluid loops
(:class:`~hisim.contracts.energy_ports.FluidLoop`) on their channels, as the generators at the other end do (PR 3 of the spec's
§9, hydronic stage E, hisim-hydronics-fxix.6). A component that declares no port and is not exempt is drawn as an
undeclared node, and only a demo may run with one (``AR-10``). The energy-port rules of
``hisim/setup_rules/energy_ports.py`` refuse a wiring that breaks a rule of the ports before the run simulates.
"""

from hisim.postprocessing.energy_balance.check import BalanceCheck, ComponentBalance, LinkBalance, Tolerance
from hisim.postprocessing.energy_balance.export import EnergyBalanceReport
from hisim.postprocessing.energy_balance.meters import MeterBalance, MeterCheck
from hisim.postprocessing.energy_balance.ports import DeclaredPorts, Exemptions, LoopColumns, Peer, PeerKind, PortSeries, Wiring

__all__ = [
    "BalanceCheck",
    "LoopColumns",
    "ComponentBalance",
    "DeclaredPorts",
    "EnergyBalanceReport",
    "Exemptions",
    "LinkBalance",
    "MeterBalance",
    "MeterCheck",
    "Peer",
    "PeerKind",
    "PortSeries",
    "Tolerance",
    "Wiring",
]

"""A fluid loop that may only heat and cooled all the same: what the balance records of it, for the setup rule ``AR-11``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np

from hisim import hydronics


@dataclass(frozen=True)
class CoolingOnAHeatingOnlyLoop:
    """A fluid loop that may not cool whose supplier removed heat from the water beyond the noise.

    A loop may cool only if every member's :class:`~hisim.contracts.energy_ports.FluidLoop` says ``may_cool``; the members of a
    loop are all the port sets its flow passes (:meth:`~.ports.Wiring.loop_members`). For example, a heat pump charging a hot-water tank whose supply
    comes back 0.5 K colder than the tank's return, at 0.1 kg/s, removes 209 W from the water in that step, although
    the tank says ``may_cool=False``. The balance books the step as cooling as the sign says
    (:meth:`~.ports.DeclaredPorts.book_by_the_supplier_s_sign`) and records it here; the setup rule ``AR-11`` refuses it.

    Attributes:
        supplier: The loop's supplier, the component that removed the heat.
        loop: The loop's id, the port set of its pump owner (``component.loop``).
        heating_only_members: The port sets on the loop that say ``may_cool=False``.
        flow: The loop's mass-flow output, at which the fault is found.
        first_step: The index of the first step beyond the noise.
        steps: The number of steps beyond the noise.
        first_heat_removed_in_watt: The heat the supplier removed from the water in the first of those steps.
        largest_heat_removed_in_watt: The largest heat the supplier removed from the water in one of those steps.
    """

    supplier: str
    loop: str
    heating_only_members: Tuple[str, ...]
    flow: str
    first_step: int
    steps: int
    first_heat_removed_in_watt: float
    largest_heat_removed_in_watt: float

    def describe(self, first_time: object) -> str:
        """Return the sentence the setup rule reports, naming the loop, its supplier, the steps and the heat.

        For example, ``the loop HeatPump.dhw heats only (DHWStorage.generator says may_cool=False), and its supplier
        HeatPump removed heat from the water in 3 steps, first 120 W in step 1234 (2021-01-13T20:30:00), up to 209 W``.

        Args:
            first_time: The time of the first step, as the result table names it.

        Returns:
            The sentence, without a trailing full stop.
        """
        return (
            f"the loop {self.loop} heats only ({', '.join(self.heating_only_members)} "
            f"{'says' if len(self.heating_only_members) == 1 else 'say'} may_cool=False), and its "
            f"supplier {self.supplier} removed heat from the water in {self.steps} steps, first "
            f"{self.first_heat_removed_in_watt:,.0f} W in step {self.first_step} ({first_time}), up to {self.largest_heat_removed_in_watt:,.0f} W"
        )

    @classmethod
    def find(
        cls,
        heat_in_kilowatt_hours: np.ndarray,
        cooling_steps: np.ndarray,
        seconds_per_timestep: float,
        *,
        supplier: str,
        loop_id: str,
        heating_only_members: Tuple[str, ...],
        flow: str,
    ) -> Optional["CoolingOnAHeatingOnlyLoop"]:
        """Return the breach of a heating-only loop whose supplier removed heat from the water in some step, else None.

        For example, ``[1.0, -0.0001, -0.5]`` kWh per 900 s step, of which only step 2 is beyond the noise of the
        convergence, give one step, step 2, in which the supplier removed 2,000 W.

        Args:
            heat_in_kilowatt_hours: The loop's heat per step, in kWh, from the supplier's side.
            cooling_steps: Which steps cool the water beyond the noise (:meth:`~.ports.DeclaredPorts.cooling_steps_of`).
            seconds_per_timestep: The length of one step, which turns a heat into a power.
            supplier: The component that supplies the loop.
            loop_id: The loop's id, its pump owner's ``component.loop``.
            heating_only_members: The members whose loop says ``may_cool=False``.
            flow: The loop's mass-flow output.

        Returns:
            The breach, or None when no step cools.
        """
        if not cooling_steps.any():
            return None
        removed_in_watt = -heat_in_kilowatt_hours[cooling_steps] * hydronics.UnitConversion.JOULES_PER_KILOWATT_HOUR / seconds_per_timestep
        return cls(
            supplier=supplier,
            loop=loop_id,
            heating_only_members=heating_only_members,
            flow=flow,
            first_step=int(np.argmax(cooling_steps)),
            steps=int(cooling_steps.sum()),
            first_heat_removed_in_watt=float(removed_in_watt[0]),
            largest_heat_removed_in_watt=float(removed_in_watt.max()),
        )

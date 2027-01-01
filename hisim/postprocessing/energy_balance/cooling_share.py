"""Read the cooling-electricity share of an electricity energy port from the result table."""

from __future__ import annotations

from typing import Any, Mapping, Optional, Protocol, Sequence, Tuple

import numpy as np
import pandas as pd

#: Fault arguments ``(component_name, message, field_name)`` returned when a cooling share cannot be read.
CoolingShareFault = Tuple[str, str, str]


class _CoolingPortLike(Protocol):
    """Subset of ``EnergyPort`` attributes read to resolve a cooling-electricity share."""

    @property
    def cooling_only(self) -> bool:
        """Whether the port carries cooling electricity alone."""

    @property
    def cooling_share_output(self) -> Optional[str]:
        """Optional companion output carrying the port's cooling share."""


class _OutputLike(Protocol):
    """Subset of ``ComponentOutput`` attributes read to resolve a cooling-electricity share."""

    component_name: str
    field_name: str
    unit: Any
    energy_port: Any


def read_cooling_kilowatt_hours(
    *,
    output: _OutputLike,
    port: _CoolingPortLike,
    kilowatt_hours: np.ndarray,
    factor: float,
    results: pd.DataFrame,
    all_outputs: Sequence[_OutputLike],
    position_of: Mapping[Tuple[str, str], int],
) -> Tuple[Optional[np.ndarray], Optional[CoolingShareFault]]:
    """Return the cooling part of an electricity port's flow per step, in kWh, and any reading fault.

    A ``cooling_only`` port is its own cooling part. A port naming a ``cooling_share_output`` reads that companion
    output from the result table, in the same unit and with the same sign as the port; a missing companion, one of
    another unit, or one that declares an energy port of its own (which would double-book it in the balance) returns
    a fault tuple for the caller to record as a :class:`~hisim.postprocessing.energy_balance.ports.ReadingFault`.

    Args:
        output: The output carrying the port.
        port: The declared port.
        kilowatt_hours: The port's whole flow per step, in kWh.
        factor: The port's unit-and-sign conversion factor into kWh per step.
        results: The result table.
        all_outputs: The run's outputs, in table order.
        position_of: Each ``(component, output)`` column index.

    Returns:
        ``(cooling_kilowatt_hours, fault)``, where at most one element is non-None.
    """
    if port.cooling_only:
        return kilowatt_hours, None
    if port.cooling_share_output is None:
        return None, None
    companion_column = position_of.get((output.component_name, port.cooling_share_output))
    if companion_column is None:
        return None, (
            output.component_name,
            f"{output.component_name}.{output.field_name} names the cooling share output "
            f"{port.cooling_share_output}, which the run does not have.",
            output.field_name,
        )
    companion = all_outputs[companion_column]
    if companion.unit != output.unit:
        return None, (
            output.component_name,
            f"{output.component_name}.{output.field_name} names {port.cooling_share_output} as its cooling "
            f"share, but that output is in {companion.unit.value}, not {output.unit.value}.",
            output.field_name,
        )
    if companion.energy_port is not None:
        return None, (
            output.component_name,
            f"{output.component_name}.{port.cooling_share_output} is the cooling share of "
            f"{output.field_name} and cannot declare an energy port of its own: the shared port already "
            "books that electricity in the balance.",
            port.cooling_share_output,
        )
    column = results.iloc[:, companion_column].to_numpy(dtype=float)
    return np.asarray(column * factor, dtype=float), None

"""Stable KPI address contract (``roadmap/kpi_address_spec.md``).

A KPI is addressed by its building, its tag, its name and, for a component KPI, its structured
source (:class:`~hisim.contracts.kpi_structure.KpiSource`). The collection key --
``"<name> (<source.name>)"`` for a component KPI, the bare name for a derived one -- is a function
of that address alone; :attr:`KpiAddress.key` is the one place it is built, and nothing ever splits
it.
"""

from dataclasses import dataclass
from typing import Optional

from hisim.contracts.kpi_structure import KpiSource


@dataclass(frozen=True)
class KpiAddress:
    """The address of one KPI entry: a function of the KPI itself, never of its neighbours.

    Attributes:
        building: The name of the building object (or district) the entry belongs to, such as ``BUI1``.
        tag: The KPI tag as written in the JSON (the ``KpiTagEnumClass`` value).
        name: The entry's own name, never qualified.
        source: The component the KPI is reported for; ``None`` for a derived KPI.
    """

    building: str
    tag: str
    name: str
    source: Optional[KpiSource] = None

    @staticmethod
    def key_for(name: str, source: Optional[KpiSource]) -> str:
        """The collection key of an entry: ``"<name> (<source.name>)"``, or the bare name without source.

        Args:
            name: The entry's own name.
            source: Its source, or ``None`` for a derived KPI.

        Returns:
            The key the collection, ``all_kpis.json`` and the goldens address the entry by.
        """
        if source is None:
            return name
        return f"{name} ({source.name})"

    @property
    def key(self) -> str:
        """The collection key of this entry (:meth:`key_for`)."""
        return self.key_for(self.name, self.source)

    @property
    def dotted(self) -> str:
        """``"<building>.<tag>.<key>"``, the golden references' flat form."""
        return f"{self.building}.{self.tag}.{self.key}"

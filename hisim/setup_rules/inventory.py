"""The inventory of every check HiSim applies to a setup: where each lives today, what it is, and where it moves.

The inventory is the one list of the checks, the 117 that move into the rules package and the 70 that stay where
they are: a parse fault of the reader, a check the reader makes while it builds the model, a device's own physics
guard, a call of the component API refused when it is made, a CI gate, a policy of the run, and
one retired check that never fired. Each record names
the check, its nature, when it runs, whether it refuses or logs, where it lives today and, for a check that moves,
the module of the rules packages (``hisim/setup_rules/``, ``hisim/energy_system/rules/``) it moves to and its stage. When a family moves, its
pull request sets each moved record's ``lives`` to its place in the package and its ``codes`` to the codes it
allocated; ``tests/rules/test_inventory.py`` holds the registry and the records in step.

The records stand in three files by what the checks read: ``document_records.py`` (the energy-system file), ``system_records.py``
(the components, their connections, the results, the costs, the run and the house) and ``gate_records.py`` (the CI). All records of a
family stand in one file, for example every ``wiring`` record in ``document_records.py``.
"""

from __future__ import annotations

from typing import ClassVar, Optional, Tuple

from hisim.setup_rules.document_records import DocumentRecords
from hisim.setup_rules.gate_records import GateRecords
from hisim.setup_rules.rule_record import RuleRecord
from hisim.setup_rules.system_records import SystemRecords


class Inventory:
    """Every check of a setup HiSim applies, in the order of the reader, the build, the run, the house and CI.

    The records of the spec of the setup kinds, section 6, joined here from the three files into the one list.
    """

    RECORDS: ClassVar[Tuple[RuleRecord, ...]] = (*DocumentRecords.RECORDS, *SystemRecords.RECORDS, *GateRecords.RECORDS)

    @classmethod
    def record(cls, rule_id: str) -> Optional[RuleRecord]:
        """Return the record with this id, for example ``energy_ports.room_heat_needs_receiver``, or ``None``."""
        return next((record for record in cls.RECORDS if record.rule_id == rule_id), None)

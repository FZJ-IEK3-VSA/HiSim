"""What the inventory of the checks writes down about one check: its nature, when it runs and where it lives."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import ClassVar, Optional, Tuple

from hisim.setup_rules.rule import RuleStage


class RuleNature(str, Enum):
    """What kind of statement a check makes, which tells a reviewer what a waiver of it would give up.

    The nature is descriptive: any rule may be waived for a kind, and the nature enforces nothing. The values are
    the letters of the inventory's tables.
    """

    #: A law of the model or a consistency the code relies on: energy is conserved, a loop closes, no result is NaN.
    LAW = "L"
    #: A domain rule about the whole system: room heat needs a receiver, a bought carrier passes a meter.
    DOMAIN = "D"
    #: A domain rule about a building, which has no subject in a plant.
    BUILDING = "B"
    #: An assumption that holds only for a household.
    RESIDENTIAL = "R"
    #: A parse fault, met before there is a document to check; it stays in the reader.
    PARSE = "P"
    #: A device's own physics guard or a class's declaration; it stays in the component.
    COMPONENT = "K"
    #: A CI gate or a contract of a test harness.
    GATE = "C"


@dataclass(frozen=True)
class RuleRecord:
    """One check HiSim applies to a setup, as the inventory records it.

    ``rule_id`` is ``<family>.<snake_name>``: for a check that moves, the family is its target module and the
    snake name is its rule's ``NAME`` with underscores (``energy_ports.room_heat_needs_receiver`` for
    ``room-heat-needs-receiver``); a check that stays is filed under ``reader``, ``run``, ``costs``,
    ``house`` or ``gate``. ``codes`` are the error codes the check carries today, empty where it has none yet.
    ``checks`` says what it checks, ``lives`` where it lives (a path with ``Class.method``; a module of a rules
    package once moved), ``when`` when it runs and ``enforcement`` whether it refuses (``E``), only logs (``L``) or either.
    ``target`` is the module of the rules package it moves to and ``stage`` the stage it runs at there; both are
    ``None`` for a check that stays. ``note`` holds what the inventory adds: a qualification of the nature, the
    scope a gate gets, or why a check stays.
    """

    rule_id: str
    nature: RuleNature
    when: str
    enforcement: str
    checks: str
    lives: str
    codes: Tuple[str, ...] = ()
    target: Optional[str] = None
    stage: Optional[RuleStage] = None
    note: str = ""

    #: Where a moved check lives: a module of either rules package.
    PACKAGE_PATHS: ClassVar[Tuple[str, ...]] = ("hisim/setup_rules/", "hisim/energy_system/rules/")

    @property
    def family(self) -> str:
        """The part of the id before the dot: the target module of a moved check, or the group of one that stays."""
        return self.rule_id.partition(".")[0]

    @property
    def in_package(self) -> bool:
        """Whether the check already lives in a rules package, as a rule the catalogues collect."""
        return self.lives.startswith(self.PACKAGE_PATHS)

    @property
    def moves(self) -> bool:
        """Whether the check moves into the rules package, or has moved; a check with no target stays where it is."""
        return self.target is not None

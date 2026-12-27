"""Every refusal by the setup rules that read an energy-system file is an ``EnergySystemError``.

The setup rules read a file at several moments of its build: as read, with its imports expanded, bound to its classes,
configured and built. Whatever they refuse there reaches the caller as one exception family, so that RenoVisor, for
example, catches it without importing the rules.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, Optional

import pytest

from hisim.energy_system import EnergySystemError, EnergySystemRuleError, load_energy_system
from hisim.energy_system.assemblies.expansion import ImportExpander
from hisim.energy_system.errors import EnergySystemStructureError
from hisim.energy_system.executor import build_energy_system
from hisim.setup_rules.registry import SetupRuleRegistry, StageFindings
from hisim.setup_rules.rule import Fault, RuleStage, SetupRuleViolation, Skip
from tests.test_energy_system_executor import Fixtures

pytestmark = pytest.mark.base


class Refusals:
    """Refusals of the registry, and a registry that refuses one subject as no rule family's own error."""

    #: The smallest file: one weather, of a declared kind.
    FILE: ClassVar[str] = "schema_version: 6\nname: x\nsetup_kind: demo\ncomponents:\n  weather:\n    class: hisim.components.weather.Weather\n    preset: default\n"

    @staticmethod
    def findings(kind: Any, violation_type: type = SetupRuleViolation) -> StageFindings:
        """Return findings of one refusing fault, one fault that is only logged and one skipped rule."""
        refusing = Fault(code="EF-12", name="configuration-stated", stage=RuleStage.LOAD, message="EF-12 at components.weather: no configuration")
        logged = Fault(code="XX-01", name="only-logged", stage=RuleStage.LOAD, message="worth a look")
        return StageFindings(RuleStage.LOAD, "LoadedDocument", kind, (refusing,), (logged,), (Skip("XX-02", ("EF-12",)),), violation_type)

    @classmethod
    def refuse(cls, monkeypatch: pytest.MonkeyPatch, subject_name: str) -> None:
        """Make the registry refuse every subject of this class name with a plain violation; it judges the others itself."""
        judge = SetupRuleRegistry.run

        def run(registry: SetupRuleRegistry, stage: RuleStage, subject: Any, kind: Any) -> StageFindings:
            """Refuse the named subject, or run the rules."""
            if type(subject).__name__ == subject_name:
                raise cls.findings(kind).violation()
            return judge(registry, stage, subject, kind)

        monkeypatch.setattr(SetupRuleRegistry, "run", run)


@pytest.mark.parametrize("cause", [None, ImportError("no module")], ids=["without-cause", "with-cause"])
def test_a_plain_violation_is_wrapped_with_everything_it_holds(cause: Optional[ImportError]) -> None:
    """Catches a wrapped refusal that loses its faults, its findings or the error behind it."""
    plain = Refusals.findings(load_energy_system(Refusals.FILE).setup_kind).violation()

    with pytest.raises(EnergySystemRuleError) as raised:
        with EnergySystemRuleError.wrapping_violations(cause):
            raise plain

    assert isinstance(raised.value, EnergySystemError) and isinstance(raised.value, SetupRuleViolation)
    assert raised.value.to_dict() == plain.to_dict() and str(raised.value) == str(plain)
    assert raised.value.findings is plain.findings and plain.findings is not None
    assert raised.value.__cause__ is (plain if cause is None else cause)


@pytest.mark.parametrize("cause", [None, ImportError("no module")], ids=["without-cause", "with-cause"])
def test_the_error_of_a_rule_family_leaves_as_it_is(cause: Optional[ImportError]) -> None:
    """Catches a family's own error replaced by the general one, which an ``except`` of the family would then miss."""
    own = Refusals.findings(load_energy_system(Refusals.FILE).setup_kind, EnergySystemStructureError).violation()

    with pytest.raises(EnergySystemStructureError) as raised:
        with EnergySystemRuleError.wrapping_violations(cause):
            raise own

    assert raised.value is own and own.__cause__ is cause


def test_loading_a_file_raises_an_energy_system_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a reader of a file, RenoVisor for one, forced to import the setup rules to catch a refusal."""
    Refusals.refuse(monkeypatch, "LoadedDocument")

    with pytest.raises(EnergySystemRuleError, match="configuration-stated"):
        load_energy_system(Refusals.FILE)


@pytest.mark.parametrize("subject_name", ["LoadedDocument", "BoundDocument", "ConfiguredDocument", "BuiltDocument"])
def test_building_a_file_raises_an_energy_system_error_at_every_stage(subject_name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches one stage of the build that lets the registry's own error out."""
    Refusals.refuse(monkeypatch, subject_name)

    with pytest.raises(EnergySystemRuleError, match="configuration-stated"):
        build_energy_system(Fixtures.MINIMAL, Fixtures.parameters(tmp_path))


def test_expanding_imports_raises_an_energy_system_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the expansion of a file's imports letting the registry's own error out."""
    Refusals.refuse(monkeypatch, "SimpleNamespace")
    subject: Any = SimpleNamespace(model=load_energy_system(Refusals.FILE), refusals=())

    with pytest.raises(EnergySystemRuleError, match="configuration-stated"):
        ImportExpander.judge(subject)

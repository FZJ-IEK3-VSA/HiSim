"""Gives a device a cost subject of its own where a stage of a plan puts another kind of device in the place of the old one.

A composed energy system names a device by its place in the house, so the gas boiler of today and the pellet boiler a later
stage replaces it with are both "heating-Boiler". The economics price and publish one subject per name, and one row for both
would show the gas boiler's maintenance and renewals as the pellet boiler's. The pellet boiler of stage 1 is therefore
"heating-Boiler#exchange_stage1" in the economics.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple, TypeVar

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.port_energies import PeerKind, PortEnergies
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import ExistingAsset, ExistingAssetRegister
from hisim.economics.staged import Stage
from hisim.economics.staged_record import EconomicsStageRecord, StageDevice
from hisim.loadtypes import ComponentType

Value = TypeVar("Value")


@dataclass(frozen=True)
class _InstalledDevice:
    """One device installed in the preceding stage at a raw place name.

    Attributes:
        asset_class: The asset class the cost facts state.
        device: The device identity from the stage's `EconomicsStageRecord`, or None when not stated.
        subject: The subject name carried in the plan for that installation.
    """

    asset_class: ComponentType
    device: Optional[StageDevice]
    subject: str


class ExchangedSubjects:
    """Names the subject of a device that takes the place of another device or returns after removal, and applies the names to a plan.

    Comparing each stage against the one before it, a device keeps its previous subject name only when the preceding
    stage already had a device at the same place, of the same asset class and with a compatible device identity
    (`StageDevice.continued_by`). When the asset class changes, the device identity describes another unit (e.g. an
    air-source heat pump replaced by a ground-source one, a battery with another power, or a solar array replaced on a
    smaller roof share), or a device was absent from the preceding stage after appearing earlier (removed and re-added),
    the stage gets a subject of its own (`{subject}#exchange_stage{stage}`) so it is booked as a new purchase.
    """

    #: The device's subject: the name of its place in the house and the stage that put it there.
    NAME: ClassVar[str] = "{subject}#exchange_stage{stage}"

    @classmethod
    def name(cls, subject: str, stage: int) -> str:
        """Return the subject name of the device that stage `stage` puts in the place `subject`."""
        return cls.NAME.format(subject=subject, stage=stage)

    @classmethod
    def names_by_stage(
        cls, stages: Sequence[Stage], records: Optional[Sequence[Optional[EconomicsStageRecord]]] = None
    ) -> Tuple[Dict[str, str], ...]:
        """Return, for every stage, the place names whose device has a subject of its own, with that subject.

        Example: gas boiler, pellet boiler from stage 1, unchanged in stage 2 gives
        ``({}, {"heating-Boiler": "heating-Boiler#exchange_stage1"}, {"heating-Boiler": "heating-Boiler#exchange_stage1"})``.
        A device absent from stage `k` and present again in stage `m > k` gets `{subject}#exchange_stage{m}` so it is
        booked as a new purchase rather than carried over from before stage `k`.

        Args:
            stages: The plan, with the subjects as the stages' simulations name them.
            records: Optional per-stage `EconomicsStageRecord` carrying device identities (`devices`); must match
                `stages` in length when given.

        Raises:
            ValueError: If `records` is given and has a different length than `stages`.
        """
        if records is not None and len(records) != len(stages):
            raise ValueError(f"records has {len(records)} entries, expected {len(stages)} (one per stage).")
        seen: Set[str] = set()
        previous: Dict[str, _InstalledDevice] = {}
        names_by_stage: List[Dict[str, str]] = []
        for index, stage in enumerate(stages):
            record = None if records is None else records[index]
            current: Dict[str, _InstalledDevice] = {}
            names: Dict[str, str] = {}
            for item in stage.inputs.cost_facts:
                if item.facts.is_not_installed():
                    continue
                device = None if record is None else record.devices.get(item.subject)
                before = previous.get(item.subject)
                if before is None:
                    name = cls.name(item.subject, index) if item.subject in seen else item.subject
                elif before.asset_class is not item.facts.asset_class or cls._is_other_device(before.device, device):
                    name = cls.name(item.subject, index)
                else:
                    name = before.subject
                current[item.subject] = _InstalledDevice(item.facts.asset_class, device, name)
                seen.add(item.subject)
                if name != item.subject:
                    names[item.subject] = name
            previous = current
            names_by_stage.append(names)
        return tuple(names_by_stage)

    @staticmethod
    def _is_other_device(before: Optional[StageDevice], now: Optional[StageDevice]) -> bool:
        """Return whether two consecutive stages' device records describe another device rather than the same one or an extension."""
        if before is None and now is None:
            return False
        if before is None or now is None:
            return True
        return not before.continued_by(now)

    @classmethod
    def in_stages(cls, stages: Sequence[Stage], names_by_stage: Sequence[Mapping[str, str]]) -> List[Stage]:
        """Return the plan with the subjects of every stage renamed; a stage without a new name is returned as it was."""
        installed_by_stage = [
            frozenset(item.subject for item in stage.inputs.cost_facts if not item.facts.is_not_installed())
            for stage in stages
        ]
        return [
            replace(stage, inputs=cls._in_inputs(stage.inputs, names, None if index == 0 else installed_by_stage[index - 1])) if names else stage
            for index, (stage, names) in enumerate(zip(stages, names_by_stage, strict=True))
        ]

    @classmethod
    def in_record(cls, record: EconomicsStageRecord, names: Mapping[str, str]) -> EconomicsStageRecord:
        """Return a stage's record with its own subjects renamed.

        The subjects a measure replaces are those of the reference, which keep their names. So the pellet boiler
        "heating-Boiler#exchange_stage1" replaces "heating-Boiler", the gas boiler.
        """
        return replace(
            record,
            subjects=cls._with_keys(record.subjects, names),
            unpriced_subjects=tuple(names.get(subject, subject) for subject in record.unpriced_subjects),
            costless_subjects=tuple(names.get(subject, subject) for subject in record.costless_subjects),
            subject_notes=cls._with_keys(record.subject_notes, names),
            replaces_subjects=cls._with_keys(record.replaces_subjects, names),
            devices=cls._with_keys(record.devices, names),
        )

    @classmethod
    def _in_inputs(
        cls, inputs: EvaluationInputs, names: Mapping[str, str], previous_subjects: Optional[FrozenSet[str]] = None
    ) -> EvaluationInputs:
        """Return a stage's inputs with every field that names a cost subject renamed, including `port_energies`.

        A kept register entry (`replaced_by_asset_classes` empty) and a register entry for a subject absent from the
        preceding stage are never bound to an exchanged or re-added subject name, so a device taken down and re-added
        is bought anew instead of matching the building's old asset.
        """
        register = inputs.existing_assets
        return replace(
            inputs,
            cost_facts=[SubjectCostFacts(names.get(item.subject, item.subject), cls._in_facts(item.facts, names)) for item in inputs.cost_facts],
            existing_assets=None if register is None else ExistingAssetRegister(
                assets=[cls._in_asset(asset, names, previous_subjects) for asset in register.assets]
            ),
            component_sources=None if inputs.component_sources is None else cls._with_keys(inputs.component_sources, names),
            port_energies=None if inputs.port_energies is None else cls._in_port_energies(inputs.port_energies, names),
        )

    @staticmethod
    def _in_asset(
        asset: ExistingAsset, names: Mapping[str, str], previous_subjects: Optional[FrozenSet[str]]
    ) -> ExistingAsset:
        """Return a register entry renamed to its exchanged subject only when it replaces a device present in the stage before."""
        if asset.subject is None or asset.subject not in names or not asset.replaced_by_asset_classes:
            return asset
        if previous_subjects is not None and asset.subject not in previous_subjects:
            return asset
        return replace(asset, subject=names[asset.subject])

    @staticmethod
    def _in_port_energies(port_energies: PortEnergies, names: Mapping[str, str]) -> PortEnergies:
        """Return `port_energies` with renamed subjects on its ports, component peers and fluid-loop tags."""
        return PortEnergies(
            ports=tuple(
                replace(
                    port,
                    subject=names.get(port.subject, port.subject),
                    peer=names.get(port.peer, port.peer) if port.peer_kind is PeerKind.COMPONENT else port.peer,
                )
                for port in port_energies.ports
            ),
            loop_tags=tuple(replace(tag, subject=names.get(tag.subject, tag.subject)) for tag in port_energies.loop_tags),
            meters=port_energies.meters,
        )

    @staticmethod
    def _in_facts(facts: ComponentCostFacts, names: Mapping[str, str]) -> ComponentCostFacts:
        """Return a subject's facts with the subject it shares its work with renamed (`ComponentCostFacts.share_is_beside_subject`)."""
        beside = facts.share_is_beside_subject
        return replace(facts, share_is_beside_subject=names[beside]) if beside is not None and beside in names else facts

    @staticmethod
    def _with_keys(values: Mapping[str, Value], names: Mapping[str, str]) -> Dict[str, Value]:
        """Return a mapping by subject with its keys renamed, in the same order."""
        return {names.get(subject, subject): value for subject, value in values.items()}

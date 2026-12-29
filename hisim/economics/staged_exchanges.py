"""Gives a device a cost subject of its own where a stage of a plan puts another device in the place of the old one.

A composed energy system names a device by its place in the house, so the gas boiler of today and the pellet boiler a later
stage replaces it with are both "heating-Boiler". The economics price and publish one subject per name, and one row for both
would show the gas boiler's maintenance and renewals as the pellet boiler's. The pellet boiler of stage 1 is therefore
"heating-Boiler#exchange_stage1" in the economics.

The same holds for another device of the same kind, such as a ground-source heat pump in the place of an air-source one, and
for a device that one stage takes away and a later one has again: each is a new purchase.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple, TypeVar

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.port_energies import PeerKind, PortEnergies
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import ExistingAsset, ExistingAssetRegister
from hisim.economics.staged import Stage, StagedEvaluationError
from hisim.economics.staged_record import EconomicsStageRecord, StageDevice, StageDevices
from hisim.loadtypes import ComponentType

Value = TypeVar("Value")


@dataclass(frozen=True)
class _InstalledDevice:
    """One device installed in the preceding stage at a raw place name.

    Attributes:
        asset_class: The asset class the cost facts state.
        device: Which device it is, from the stage's `EconomicsStageRecord`; None for a part the record tells nothing more
            about, such as a hot-water cylinder.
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

    A device that takes the place of the old one under another name of its own needs no such name and gets none: the air-source
    heat pump `heating-HeatPump` after the gas boiler `heating-Boiler`, or the modules `pv-azimuth_180_tilt_30_renewed-PVSystem`
    in the place of the building's `pv-azimuth_180_tilt_30-PVSystem`.
    """

    #: The device's subject: the name of its place in the house and the stage that put it there.
    NAME: ClassVar[str] = "{subject}#exchange_stage{stage}"

    #: What a stage is refused with whose record leaves open which device it has.
    UNKNOWN_DEVICE_MESSAGE: ClassVar[str] = (
        "stage #{index} ({label!r}) has the part {subject!r} of the class {asset_class}, and {key}.{devices} of its mapping report, or of "
        "the stage's before it, does not say which device that is, so a new one cannot be told from the old one. Translate the "
        "stages again with this image."
    )

    @classmethod
    def name(cls, subject: str, stage: int) -> str:
        """Return the subject name of the device that stage `stage` puts in the place `subject`."""
        return cls.NAME.format(subject=subject, stage=stage)

    @staticmethod
    def installed(stage: Stage) -> Dict[str, ComponentCostFacts]:
        """Return the parts a stage has, by subject. One of size 0 is declared and not installed, so it is not among them."""
        return {item.subject: item.facts for item in stage.inputs.cost_facts if not item.facts.is_not_installed()}

    @classmethod
    def names_by_stage(cls, stages: Sequence[Stage], records: Sequence[EconomicsStageRecord]) -> Tuple[Dict[str, str], ...]:
        """Return, for every stage, the place names whose device has a subject of its own, with that subject.

        Example: gas boiler, pellet boiler from stage 1, unchanged in stage 2 gives
        ``({}, {"heating-Boiler": "heating-Boiler#exchange_stage1"}, {"heating-Boiler": "heating-Boiler#exchange_stage1"})``.
        A device absent from stage `k` and present again in stage `m > k` gets `{subject}#exchange_stage{m}` so it is
        booked as a new purchase rather than carried over from before stage `k`.

        Args:
            stages: The plan, with the subjects as the stages' simulations name them.
            records: The stages' economics stage records, one per stage, which say which device each part is (`devices`).

        Raises:
            StagedEvaluationError: If the record of a stage does not say which device a part is although it has to
                (`_is_device_known`).
            ValueError: If there is not one record per stage.
        """
        seen: Set[str] = set()
        previous: Dict[str, _InstalledDevice] = {}
        names_by_stage: List[Dict[str, str]] = []
        for index, (stage, record) in enumerate(zip(stages, records, strict=True)):
            current: Dict[str, _InstalledDevice] = {}
            names: Dict[str, str] = {}
            for subject, facts in cls.installed(stage).items():
                before, device = previous.get(subject), record.devices.get(subject)
                if not cls._is_device_known(facts.asset_class, before=before, device=device):
                    raise StagedEvaluationError(cls.UNKNOWN_DEVICE_MESSAGE.format(
                        index=index, label=stage.label, subject=subject, asset_class=facts.asset_class.value,
                        key=EconomicsStageRecord.KEY, devices=EconomicsStageRecord.DEVICES_KEY,
                    ))
                if before is None:
                    name = cls.name(subject, index) if subject in seen else subject
                elif cls._is_other_device(facts.asset_class, before=before, device=device):
                    name = cls.name(subject, index)
                else:
                    name = before.subject
                current[subject] = _InstalledDevice(facts.asset_class, device, name)
                seen.add(subject)
                if name != subject:
                    names[subject] = name
            previous = current
            names_by_stage.append(names)
        return tuple(names_by_stage)

    @staticmethod
    def _is_device_known(asset_class: ComponentType, *, before: Optional[_InstalledDevice], device: Optional[StageDevice]) -> bool:
        """Return whether the records say enough about a part to tell a new device from the one before.

        Every battery and every solar array has a record of its kind (`StageDevices.BY_ASSET_CLASS`). Of any other part, such
        as a heat pump or a hot-water cylinder, two consecutive stages say which device it is, or neither does.

        Args:
            asset_class: The part's asset class in the stage.
            before: The device the stage before had in the same place, or None.
            device: What the stage's record says about the part, or None.
        """
        expected = StageDevices.BY_ASSET_CLASS.get(asset_class)
        if expected is not None:
            return isinstance(device, expected)
        return before is None or before.asset_class is not asset_class or (before.device is None) is (device is None)

    @staticmethod
    def _is_other_device(asset_class: ComponentType, *, before: _InstalledDevice, device: Optional[StageDevice]) -> bool:
        """Return whether a part is another device than the one the stage before had there, not the same one or a larger one."""
        if before.asset_class is not asset_class:
            return True
        return before.device is not None and device is not None and not before.device.continued_by(device)

    @classmethod
    def in_stages(cls, stages: Sequence[Stage], names_by_stage: Sequence[Mapping[str, str]]) -> List[Stage]:
        """Return the plan with the subjects of every stage renamed; a stage without a new name is returned as it was."""
        installed_by_stage = [frozenset(cls.installed(stage)) for stage in stages]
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
        return replace(
            port_energies,
            ports=tuple(
                replace(
                    port,
                    subject=names.get(port.subject, port.subject),
                    peer=names.get(port.peer, port.peer) if port.peer_kind is PeerKind.COMPONENT else port.peer,
                )
                for port in port_energies.ports
            ),
            loop_tags=tuple(replace(tag, subject=names.get(tag.subject, tag.subject)) for tag in port_energies.loop_tags),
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

"""Gives a device a cost subject of its own where a stage of a plan puts another kind of device in the place of the old one.

A composed energy system names a device by its place in the house, so the gas boiler of today and the pellet boiler a later
stage replaces it with are both "heating-Boiler". The economics price and publish one subject per name, and one row for both
would show the gas boiler's maintenance and renewals as the pellet boiler's. The pellet boiler of stage 1 is therefore
"heating-Boiler#exchange_stage1" in the economics.
"""

from __future__ import annotations

from dataclasses import replace
from typing import ClassVar, Dict, List, Mapping, Sequence, Tuple, TypeVar

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.port_energies import PeerKind, PortEnergies
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import ExistingAssetRegister
from hisim.economics.staged import Stage
from hisim.economics.staged_record import EconomicsStageRecord
from hisim.loadtypes import ComponentType

Value = TypeVar("Value")


class ExchangedSubjects:
    """Names the subject of a device that takes the place of another kind of device, and applies the names to a plan.

    Two devices are of the same kind if they are priced as the same asset class. A new gas boiler for an old one keeps the
    name and the row; a pellet boiler for a gas boiler gets its own. Every later stage that still has the pellet boiler
    calls it the same. A gas boiler that follows the pellet boiler is a third subject.
    """

    #: The device's subject: the name of its place in the house and the stage that put it there.
    NAME: ClassVar[str] = "{subject}#exchange_stage{stage}"

    @classmethod
    def name(cls, subject: str, stage: int) -> str:
        """Return the subject name of the device that stage `stage` puts in the place `subject`."""
        return cls.NAME.format(subject=subject, stage=stage)

    @classmethod
    def names_by_stage(cls, stages: Sequence[Stage]) -> Tuple[Dict[str, str], ...]:
        """Return, for every stage, the place names whose device has a subject of its own, with that subject.

        Example: gas boiler, pellet boiler from stage 1, unchanged in stage 2 gives
        ``({}, {"heating-Boiler": "heating-Boiler#exchange_stage1"}, {"heating-Boiler": "heating-Boiler#exchange_stage1"})``.
        A stage without any device in a place does not count: the next device there is compared with the last one.

        Args:
            stages: The plan, with the subjects as the stages' simulations name them.
        """
        installed: Dict[str, Tuple[ComponentType, str]] = {}
        names_by_stage: List[Dict[str, str]] = []
        for index, stage in enumerate(stages):
            names: Dict[str, str] = {}
            for item in stage.inputs.cost_facts:
                asset_class, name = installed.get(item.subject, (item.facts.asset_class, item.subject))
                if asset_class is not item.facts.asset_class:
                    name = cls.name(item.subject, index)
                installed[item.subject] = (item.facts.asset_class, name)
                if name != item.subject:
                    names[item.subject] = name
            names_by_stage.append(names)
        return tuple(names_by_stage)

    @classmethod
    def in_stages(cls, stages: Sequence[Stage], names_by_stage: Sequence[Mapping[str, str]]) -> List[Stage]:
        """Return the plan with the subjects of every stage renamed; a stage without a new name is returned as it was."""
        return [replace(stage, inputs=cls._in_inputs(stage.inputs, names)) if names else stage for stage, names in zip(stages, names_by_stage, strict=True)]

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
        )

    @classmethod
    def _in_inputs(cls, inputs: EvaluationInputs, names: Mapping[str, str]) -> EvaluationInputs:
        """Return a stage's inputs with every field that names a cost subject renamed, including `port_energies`."""
        register = inputs.existing_assets
        return replace(
            inputs,
            cost_facts=[SubjectCostFacts(names.get(item.subject, item.subject), cls._in_facts(item.facts, names)) for item in inputs.cost_facts],
            energy_attribution_by_subject_in_kwh=cls._with_keys(inputs.energy_attribution_by_subject_in_kwh, names),
            existing_assets=None if register is None else ExistingAssetRegister(
                assets=[asset if asset.subject is None else replace(asset, subject=names.get(asset.subject, asset.subject)) for asset in register.assets]
            ),
            component_sources=None if inputs.component_sources is None else cls._with_keys(inputs.component_sources, names),
            port_energies=None if inputs.port_energies is None else cls._in_port_energies(inputs.port_energies, names),
        )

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

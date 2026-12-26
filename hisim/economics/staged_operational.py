"""How a staged plan books the per-kWh (OPERATIONAL) subsidy payments of a subject a later stage splits into pieces.

When a later stage enlarges a subject, each piece (the original unit and each increment) is paid on its size share of
the energy the enlarged installation sells (`ComponentCostFacts.share_of_energy_sold`), at its own scheme's rate, so
no kWh is paid twice. In a plan year whose active stage carries the subject in pieces, a payment a stage valued on its
own energy is rebased to the piece's share of the active stage's energy; in other years it stays as the stage valued
it. A rebased payment cites what it was rebased to: the active stage's energy sold and the piece's share
(`SubsidyInputRecords`), recorded in the plan's one ledger (cost provenance spec §4.5).
"""

from __future__ import annotations

from typing import Dict, Mapping, NamedTuple, Optional, Sequence, Tuple

from hisim.economics.calculators.annualization import annualize
from hisim.economics.calculators.subsidy_inputs import SubsidyInputRecords
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.evaluator import EvaluationInputs
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.results import LifecycleCostResult
from hisim.economics.subsidies import PayoutKind


class RebasedPayment(NamedTuple):
    """The factor one plan year's operational payment is booked with, and the records the factor was computed from.

    Example: ``RebasedPayment(factor=0.75, provenance_ids=(12, 30))``: the year's payment is 0.75 of the amount the
    stage valued, citing the active stage's energy sold (12) and the piece's share of it (30).
    """

    factor: float
    provenance_ids: Tuple[int, ...]


class OperationalRebasing:
    """The per-kWh awards of a stage and the factors their payments are rebased with in years a later stage splits."""

    @staticmethod
    def awards(result: LifecycleCostResult) -> Dict[Tuple[str, str], EnergyCarrier]:
        """Return `(subject, scheme id)` -> carrier of every per-kWh (OPERATIONAL) award of one stage.

        Example: a stage whose PV array earns a per-kWh premium under "TEST_OPERATIONAL" gives
        ``{("PV", "TEST_OPERATIONAL"): EnergyCarrier.ELECTRICITY}``.
        """
        return {
            (decision.measure_subject, award.scheme_id): award.operational_carrier
            for decision in result.subsidy_decisions
            for award in decision.applied
            if award.payout_kind is PayoutKind.OPERATIONAL and award.operational_carrier is not None
        }

    @staticmethod
    def annual_energy_sold(inputs: EvaluationInputs) -> Dict[EnergyCarrier, float]:
        """Return carrier -> the energy one stage sells a year, in kWh/a, as the subsidy application annualizes it.

        Example: 625 kWh of electricity sold over a quarter year gives ``{EnergyCarrier.ELECTRICITY: 2500.0}``.
        """
        sold: Dict[EnergyCarrier, float] = {}
        for determinants in inputs.billing:
            if determinants.energy_sold_in_kwh:
                sold[determinants.carrier] = annualize(
                    determinants.energy_sold_in_kwh, inputs.simulated_period_fraction, guard_zero=True
                )
        return sold

    @staticmethod
    def share(inputs: EvaluationInputs, subject: str) -> Optional[float]:
        """Return a subject's share of the energy sold in one stage, or None when the stage has no such subject."""
        return next(
            (subject_facts.facts.share_of_energy_sold for subject_facts in inputs.cost_facts if subject_facts.subject == subject),
            None,
        )

    @classmethod
    def rebasing(
        cls,
        stage_inputs: Sequence[EvaluationInputs],
        index: int,
        operational: Mapping[Tuple[str, str], EnergyCarrier],
        active_by_year: Tuple[int, ...],
        ledger: ProvenanceLedger,
    ) -> Dict[Tuple[str, str], Dict[int, RebasedPayment]]:
        """Return how one stage's per-kWh payments are booked in years where a later stage splits their subject.

        A payment the stage valued on `share x energy` of its own is booked in such a year with the factor
        `share' x energy' / (share x energy)`, the primes being the active stage's piece and energy, and cites the
        records of those two.

        Args:
            stage_inputs: The evaluation inputs of every stage of the split plan, in stage order.
            index: The stage whose payments are asked about.
            operational: Its operational awards (`awards`).
            active_by_year: Which stage is active in each horizon year.
            ledger: The plan's provenance ledger, in which the active stages' energy and shares are recorded.

        Returns:
            `(subject, scheme id)` -> plan year -> the payment's factor and records, for the rebased awards and years
                only.
        """
        sold = {stage: cls.annual_energy_sold(stage_inputs[stage]) for stage in {index, *active_by_year}}
        rebased: Dict[Tuple[str, str], Dict[int, RebasedPayment]] = {}
        for (subject, scheme), carrier in operational.items():
            valued = (cls.share(stage_inputs[index], subject) or 1.0) * sold[index].get(carrier, 0.0)
            if valued <= 0.0:
                continue
            payments: Dict[int, RebasedPayment] = {}
            for year, active in enumerate(active_by_year):
                piece = cls.share(stage_inputs[active], subject) if active > index else None
                if piece is not None and piece < 1.0:
                    energy = sold[active].get(carrier)
                    ids = SubsidyInputRecords.record_energy_sold(
                        ledger, carrier, energy, stage_inputs[active].simulated_period_fraction, subject, piece
                    )
                    payments[year] = RebasedPayment(piece * (energy or 0.0) / valued, ids)
            if payments:
                rebased[(subject, scheme)] = payments
        return rebased

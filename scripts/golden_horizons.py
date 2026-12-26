#!/usr/bin/env python3
"""The horizon vocabulary of the golden gates: one home for the words and the one rule.

Two independent programs have to agree on which (setup, parameter set) pairs the golden gate
covers: the stdlib-only matrix emitter that fans CI out (``golden_matrix.py``, running in the
discover job before dependencies are installed) and the runner that actually executes pairs
(``runner.py``, importing all of HiSim). The horizon names, the factory mapping and the
participation rule therefore live here, in a module both can import, instead of as two copies
that drift the day one of them is edited alone.

Deliberately standard-library only, like the matrix emitter: this module is below both consumers,
so it must import neither ``hisim`` nor either of them.
"""
from __future__ import annotations

from typing import Any, ClassVar, Dict, Optional, Sequence


class HorizonVocabulary:
    """The five horizons, their ``SimulationParameters`` factories, and the participation rule.

    Everything here is validation and vocabulary: the class holds no state and is never
    instantiated. The two ``check_*`` methods are the fail-loud half — a configuration mistake
    must be a named refusal at load time, because the silent alternative is a setup vanishing
    from every gate and every matrix with nothing red anywhere.
    """

    #: Map a human-facing horizon name to the SimulationParameters factory that produces it.
    #: Selecting by factory keeps this robust to parameter-set id naming. ``july_week`` is the first
    #: week of July, the summer counterpart of ``week``, which starts on 1 January; it became possible
    #: when a mid-year start read the window's profiles (``roadmap/midyear_start_epic.md``, hisim-midyear-windows-9g2.8).
    #: ``october_week`` is the first week of October, in which the heating season switches off and on again.
    HORIZON_FACTORIES: ClassVar[Dict[str, str]] = {
        "day": "one_day_only",
        "week": "one_week_only",
        "july_week": "one_week_july",
        "october_week": "one_week_october",
        "year": "full_year",
    }

    #: The reverse view: which horizon a parameter set's factory belongs to.
    FACTORY_HORIZONS: ClassVar[Dict[str, str]] = {
        factory: horizon for horizon, factory in HORIZON_FACTORIES.items()
    }

    @classmethod
    def runs_parameter_set(cls, parameter_sets: Optional[Sequence[str]], parameter_set_id: str) -> bool:
        """Whether a setup runs one parameter set of the config.

        Example: a setup with ``"parameter_sets": ["one_week_60s"]`` runs the January week at 60 s and nothing else. This
        is the one participation rule the emitter and the runner share.

        Args:
            parameter_sets: the ids the setup's entry names, checked by :meth:`check_parameter_sets`, or ``None`` for no
                restriction.
            parameter_set_id: the id of a parameter set of the config.

        Returns:
            bool: True when the setup carries no restriction or names the parameter set.
        """
        return parameter_sets is None or parameter_set_id in parameter_sets

    @classmethod
    def check_parameter_sets(cls, parameter_sets: Any, known: Sequence[str], where: str) -> None:
        """Refuses a malformed ``parameter_sets`` entry of a setup with a message naming the setup.

        An empty list would drop the setup from every gate with no error anywhere, a bare string would be read letter by
        letter, and a misspelt id would leave out the run it was meant for.

        Args:
            parameter_sets: the raw config value; ``None`` (no restriction) is valid.
            known: the ids of the config's parameter sets.
            where: how the message names the offending entry.

        Raises:
            ValueError: for a value that is not a list, an empty list, or an id the config has no parameter set for.
        """
        if parameter_sets is None:
            return
        if not isinstance(parameter_sets, list):
            raise ValueError(
                f"{where}: 'parameter_sets' must be a list of parameter-set ids, not {type(parameter_sets).__name__} ({parameter_sets!r})."
            )
        if not parameter_sets:
            raise ValueError(
                f"{where}: 'parameter_sets' is an empty list, so the setup would run nothing at all; drop the key to run every "
                "parameter set, or name the ones it runs."
            )
        unknown = [parameter_set for parameter_set in parameter_sets if parameter_set not in known]
        if unknown:
            raise ValueError(f"{where} names unknown parameter sets {unknown}; the config has {sorted(known)}.")

    @classmethod
    def check_factory(cls, factory: Any, where: str) -> None:
        """Refuses a parameter-set factory the horizon vocabulary does not know.

        An unmapped factory would belong to no horizon, and no CI tier would run its parameter set. A new factory
        therefore has to enter :attr:`HORIZON_FACTORIES` before a parameter set may use it.

        Args:
            factory: the raw factory name from the config.
            where: how the message names the offending entry.

        Raises:
            ValueError: when the factory is not a key of :attr:`FACTORY_HORIZONS`.
        """
        if factory not in cls.FACTORY_HORIZONS:
            raise ValueError(
                f"{where} uses factory {factory!r}, which maps to no horizon; "
                f"known factories: {sorted(cls.FACTORY_HORIZONS)}. Add the factory to "
                "HORIZON_FACTORIES before a parameter set may use it."
            )

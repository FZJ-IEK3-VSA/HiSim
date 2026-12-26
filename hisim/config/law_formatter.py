"""Deterministic formatting of :class:`~hisim.config.laws.SizingLaw` trees into readable sentences.

Every expression law is built from the small AST in :mod:`hisim.config.laws` and carries its
author-facing Python spelling in ``describe()`` (such as ``Size.HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS``
or ``Self("maximal_thermal_power_in_watt")``). That spelling is exact for error messages and
introspection, but leaks Python enum names and repr tokens into the realized audit.

:class:`SizingLawFormatter` walks the live AST and renders each law as an expert-readable
equation using the clean labels declared on ``Size.*`` terms and bare sibling field names for
``Self(...)`` terms. Expression laws never carry a hand-written override, so the sentence can
never drift from the formula; opaque :class:`~hisim.config.laws._FunctionLaw` instances keep
their declared description.
"""

from __future__ import annotations

import enum
from typing import Any, ClassVar, Tuple, Union

from hisim.config.laws import (
    SizingLaw,
    _ClampedLaw,
    _ConstantLaw,
    _FactTerm,
    _FunctionLaw,
    _ManyTerm,
    _MinimumLaw,
    _RoundedLaw,
    _ScaledLaw,
    _SelfTerm,
    _StepRoundedLaw,
    _SumLaw,
)


class SizingLawFormatter:
    """Renders any live :class:`SizingLaw` AST into a concise developer-English equation.

    Every expression operator is handled explicitly so that an unknown :class:`SizingLaw`
    subclass fails loudly instead of silently leaking ``Size.`` or ``Self(`` tokens into the
    realized audit.
    """

    #: Upper magnitude up to which an integer-valued float renders without decimal point or
    #: exponent (``500.0`` -> ``"500"``).
    EXACT_INTEGER_LIMIT: ClassVar[float] = 1e12

    #: Significant digits kept when rendering a non-integer float factor or bound.
    SIGNIFICANT_DIGITS: ClassVar[int] = 6

    #: AST node types whose rendering is compound (infix, suffixed, or multi-word aggregation)
    #: and must be bracketed when multiplied by a scalar factor so operator precedence stays clear.
    COMPOUND_OPERAND_TYPES: ClassVar[Tuple[type, ...]] = (
        _ScaledLaw,
        _ClampedLaw,
        _RoundedLaw,
        _StepRoundedLaw,
        _SumLaw,
    )

    @classmethod
    def format(cls, sizing_law: SizingLaw) -> str:
        """Walks ``sizing_law`` and renders a clean, deterministic explanation of what it computes.

        Args:
            sizing_law: The live :class:`SizingLaw` AST node to format.

        Returns:
            A concise developer-English equation or sentence without ``Size.`` or ``Self(`` tokens.

        Raises:
            TypeError: If ``sizing_law`` is an unrecognised :class:`SizingLaw` subclass.
        """
        if isinstance(sizing_law, _ManyTerm):
            text = f"every {cls._fact_label(sizing_law)}"
        elif isinstance(sizing_law, _FactTerm):
            text = cls._fact_label(sizing_law)
        elif isinstance(sizing_law, _SelfTerm):
            text = sizing_law.field_name
        elif isinstance(sizing_law, _SumLaw) and isinstance(sizing_law.inner, _ManyTerm):
            text = f"sum of {cls._fact_label(sizing_law.inner)} across providers"
        elif isinstance(sizing_law, _SumLaw):
            text = f"sum of {cls.format(sizing_law.inner)}"
        elif isinstance(sizing_law, _MinimumLaw):
            text = f"min({cls.format(sizing_law.first)}, {cls.format(sizing_law.second)})"
        elif isinstance(sizing_law, _ScaledLaw):
            text = f"{cls._format_number(sizing_law.factor)} * {cls._format_factor_operand(sizing_law.inner)}"
        elif isinstance(sizing_law, _ClampedLaw):
            text = cls._format_clamped(sizing_law)
        elif isinstance(sizing_law, _RoundedLaw):
            unit = "decimal" if sizing_law.digits == 1 else "decimals"
            text = f"{cls.format(sizing_law.inner)}, rounded to {sizing_law.digits} {unit}"
        elif isinstance(sizing_law, _StepRoundedLaw):
            text = f"{cls.format(sizing_law.inner)}, rounded to nearest {cls._format_number(sizing_law.step)}"
        elif isinstance(sizing_law, _ConstantLaw):
            text = f"constant {cls._format_constant(sizing_law.value)}"
        elif isinstance(sizing_law, _FunctionLaw):
            text = sizing_law.describe()
        else:
            raise TypeError(
                f"SizingLawFormatter cannot format unknown SizingLaw subclass {type(sizing_law).__name__}"
            )
        return text

    @classmethod
    def _fact_label(cls, term: _FactTerm) -> str:
        """Returns the term's clean declared label, falling back to its snake_case field name."""
        return term.label if term.label else term.field_name

    @classmethod
    def _format_factor_operand(cls, inner: SizingLaw) -> str:
        """Renders the right operand of a scalar product, bracketing compound subexpressions."""
        rendered = cls.format(inner)
        if isinstance(inner, cls.COMPOUND_OPERAND_TYPES):
            return f"({rendered})"
        return rendered

    @classmethod
    def _format_clamped(cls, clamped: _ClampedLaw) -> str:
        """Renders lower and/or upper clamp bounds as readable trailing clauses."""
        rendered = cls.format(clamped.inner)
        if clamped.minimum is not None:
            rendered += f", at least {cls._format_number(clamped.minimum)}"
        if clamped.maximum is not None:
            rendered += f", at most {cls._format_number(clamped.maximum)}"
        return rendered

    @classmethod
    def _format_number(cls, value: Union[int, float]) -> str:
        """Formats a numeric constant cleanly without trailing ``.0`` or noisy float tails."""
        if isinstance(value, bool):
            return str(value)
        if isinstance(value, int):
            return str(value)
        if value.is_integer() and abs(value) < cls.EXACT_INTEGER_LIMIT:
            return str(int(value))
        return f"{value:.{cls.SIGNIFICANT_DIGITS}g}"

    @classmethod
    def _format_constant(cls, value: Any) -> str:
        """Formats the payload of a :class:`_ConstantLaw` for human readers."""
        if isinstance(value, enum.Enum):
            return value.name
        if isinstance(value, bool):
            return str(value)
        if isinstance(value, (int, float)):
            return cls._format_number(value)
        if value is None:
            return "None"
        return repr(value)

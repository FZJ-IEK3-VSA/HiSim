"""Deterministic formatting of :class:`~hisim.config.laws.SizingLaw` trees into readable sentences.

Every expression law is built from the small AST in :mod:`hisim.config.laws` and carries its
author-facing Python spelling in ``describe()`` (such as ``Size.HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS``
or ``Self("maximal_thermal_power_in_watt")``). That spelling is exact for error messages and
introspection, but leaks Python enum names and repr tokens into the realized audit.

:class:`SizingLawFormatter` walks the live AST and renders each law as an expert-readable
equation using the clean labels declared on ``Size.*`` terms and bare sibling field names for
``Self(...)`` terms. Expression laws never carry a hand-written override, so the sentence always
follows the formula. A law written as a function (:class:`~hisim.config.laws._FunctionLaw`) cannot be
walked: its declared description is both its spelling and its sentence. Factors, bounds and steps are
rounded to six significant digits to stay readable (``1 / 365`` reads ``0.00273973``); the exact
numbers stand in the audit's ``law`` beside the sentence.
"""

from __future__ import annotations

import enum
from typing import Any, ClassVar, Tuple

from hisim.config.laws import (
    SizingError,
    SizingLaw,
    _ClampedLaw,
    _ConstantLaw,
    _FactTerm,
    _FunctionLaw,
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

    #: The laws whose rendering may hold a comma, bracketed inside ``min(..., ...)``: without the
    #: brackets, ``min(x, at least 5, y)`` reads as three arguments.
    BRACKETED_IN_MINIMUM: ClassVar[Tuple[type, ...]] = (_ClampedLaw, _RoundedLaw, _StepRoundedLaw, _FunctionLaw)

    #: The laws bracketed behind a factor, so the factor applies to the whole of them.
    BRACKETED_BEHIND_FACTOR: ClassVar[Tuple[type, ...]] = BRACKETED_IN_MINIMUM + (_ScaledLaw, _SumLaw)

    #: The laws bracketed before a trailing clause: ``(1.1 * x), at least 5000`` bounds the product,
    #: while ``1.1 * x, at least 5000`` could also be read as bounding ``x``.
    BRACKETED_BEFORE_CLAUSE: ClassVar[Tuple[type, ...]] = (_ScaledLaw, _FunctionLaw)

    @classmethod
    def format(cls, sizing_law: SizingLaw) -> str:
        """Walks ``sizing_law`` and renders a clean, deterministic explanation of what it computes.

        Args:
            sizing_law: The live :class:`SizingLaw` AST node to format.

        Returns:
            A concise developer-English equation or sentence without ``Size.`` or ``Self(`` tokens.

        Raises:
            SizingError: If ``sizing_law`` is an unrecognised :class:`SizingLaw` subclass.
        """
        if isinstance(sizing_law, _FactTerm):
            text = sizing_law.label
        elif isinstance(sizing_law, _SelfTerm):
            text = sizing_law.field_name
        elif isinstance(sizing_law, _SumLaw):
            text = f"sum of {cls.format(sizing_law.inner)} across providers"
        elif isinstance(sizing_law, _MinimumLaw):
            first = cls._format_operand(sizing_law.first, cls.BRACKETED_IN_MINIMUM)
            second = cls._format_operand(sizing_law.second, cls.BRACKETED_IN_MINIMUM)
            text = f"min({first}, {second})"
        elif isinstance(sizing_law, _ScaledLaw):
            operand = cls._format_operand(sizing_law.inner, cls.BRACKETED_BEHIND_FACTOR)
            text = f"{cls._format_number(sizing_law.factor)} * {operand}"
        elif isinstance(sizing_law, _ClampedLaw):
            text = cls._format_clamped(sizing_law)
        elif isinstance(sizing_law, _RoundedLaw):
            unit = "decimal" if sizing_law.digits == 1 else "decimals"
            operand = cls._format_operand(sizing_law.inner, cls.BRACKETED_BEFORE_CLAUSE)
            text = f"{operand}, rounded to {sizing_law.digits} {unit}"
        elif isinstance(sizing_law, _StepRoundedLaw):
            operand = cls._format_operand(sizing_law.inner, cls.BRACKETED_BEFORE_CLAUSE)
            text = f"{operand}, rounded to nearest {cls._format_number(sizing_law.step)}"
        elif isinstance(sizing_law, _ConstantLaw):
            text = f"constant {cls._format_constant(sizing_law.value)}"
        elif isinstance(sizing_law, _FunctionLaw):
            text = sizing_law.describe()
        else:
            raise SizingError(f"SizingLawFormatter cannot format the unknown SizingLaw subclass {type(sizing_law).__name__}")
        return text

    @classmethod
    def _format_operand(cls, inner: SizingLaw, bracketed_types: Tuple[type, ...]) -> str:
        """Renders a law standing inside another one, in brackets if it is one of ``bracketed_types``."""
        rendered = cls.format(inner)
        return f"({rendered})" if isinstance(inner, bracketed_types) else rendered

    @classmethod
    def _format_clamped(cls, clamped: _ClampedLaw) -> str:
        """Renders lower and/or upper clamp bounds as readable trailing clauses."""
        rendered = cls._format_operand(clamped.inner, cls.BRACKETED_BEFORE_CLAUSE)
        if clamped.minimum is not None:
            rendered += f", at least {cls._format_number(clamped.minimum)}"
        if clamped.maximum is not None:
            rendered += f", at most {cls._format_number(clamped.maximum)}"
        return rendered

    @classmethod
    def _format_number(cls, value: float) -> str:
        """Formats a numeric constant cleanly without trailing ``.0`` or noisy float tails."""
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
        if isinstance(value, (int, float)):
            return cls._format_number(value)
        return repr(value)

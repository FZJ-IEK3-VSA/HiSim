"""Compare the frozen RenoVisor catalogue table against ``measures.yaml`` (T-CAT)."""

from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.request import CatalogueTable, OptionSpec, ValueType


def assert_catalogue_matches(
    measures_path: Optional[Path] = None,
    frozen_table: Optional[Mapping[str, Sequence[OptionSpec]]] = None,
) -> None:
    """Raise when the frozen catalogue table does not equal ``measures.yaml`` (T-CAT).

    Args:
        measures_path: The file to compare against; the vendored copy when omitted.
        frozen_table: The table to check, as :attr:`CatalogueTable.BY_ID` shapes it;
            :attr:`CatalogueTable.BY_ID` itself when omitted. A test passes a drifted copy.

    Raises:
        AssertionError: Naming the first difference. A catalogue edit has to be a deliberate
            change to :class:`hisim.renovisor.request.CatalogueTable`, not a surprise in a
            user's refused request. Also when an option the frozen table types
            :attr:`ValueType.MATERIAL` is not named :attr:`CatalogueTable.MATERIAL`: the code
            tells a material option by its type and the catalogue by its name, so the two have
            to agree.
    """
    table = CatalogueTable.BY_ID if frozen_table is None else frozen_table
    misnamed = sorted(
        f"{measure_id}.{option.name}"
        for measure_id, options in table.items()
        for option in options
        if option.value_type is ValueType.MATERIAL and option.name != CatalogueTable.MATERIAL
    )
    if misnamed:
        raise AssertionError(
            f"the frozen catalogue table types {misnamed} as a material, but only an option named "
            f"'{CatalogueTable.MATERIAL}' may be one"
        )
    if measures_path is None:
        catalogue = ContractFiles.measures()
    else:
        with measures_path.open(encoding="utf-8") as handle:
            catalogue = yaml.safe_load(handle)
    from_file: Dict[str, List[Tuple[Any, ...]]] = {
        str(measure["id"]): [_declared_shape(option) for option in (measure.get("options") or [])]
        for measure in catalogue["measures"]
    }
    frozen = {measure_id: [_frozen_shape(option) for option in options] for measure_id, options in table.items()}
    if frozen != from_file:
        missing = sorted(set(from_file) - set(frozen))
        extra = sorted(set(frozen) - set(from_file))
        changed = sorted(
            measure_id
            for measure_id in set(frozen) & set(from_file)
            if frozen[measure_id] != from_file[measure_id]
        )
        raise AssertionError(
            "the frozen catalogue table and measures.yaml disagree: "
            f"missing {missing}, extra {extra}, changed {changed}"
        )


def _declared_shape(option: Mapping[str, Any]) -> Tuple[Any, ...]:
    """Return what T-CAT compares of one catalogue option, as ``measures.yaml`` declares it.

    The shape is ``(name, access level, value type, values, fields)``, where ``fields`` is the same
    shape for every field of an array option's records and ``None`` for any other option. Example:
    ``windows.glazing_panes`` is ``("glazing_panes", "basic", "integer", (1, 2, 3), None)``. A
    key the comparison does not read, such as a ``required_when_stated`` or a ``plan_only`` the
    catalogue dropped with contract ``7df3b02``, fails it (:attr:`CatalogueTable.DECLARED_OPTION_KEYS`).

    Args:
        option: One entry of a measure's ``options`` (or of an array option's ``items``).

    Returns:
        The tuple :func:`_frozen_shape` returns for the frozen table's equal option.
    """
    unread = sorted(set(option) - CatalogueTable.DECLARED_OPTION_KEYS)
    if unread:
        raise AssertionError(f"the catalogue option {option.get('name')!r} declares {unread}, which the frozen table does not carry")
    items = option.get("items")
    return (
        str(option["name"]),
        str(option["access_level"]),
        _declared_value_type(option),
        tuple(option["values"]) if option.get("values") is not None else None,
        tuple(_declared_shape(field) for field in items) if items is not None else None,
    )


def _frozen_shape(option: OptionSpec) -> Tuple[Any, ...]:
    """Return what T-CAT compares of one option of the frozen table; :func:`_declared_shape` is the file's side.

    Args:
        option: One option of :attr:`CatalogueTable.BY_ID`.

    Returns:
        ``(name, access level, value type, values, fields)``.
    """
    return (
        option.name,
        option.access_level.value,
        option.value_type.value,
        option.values,
        tuple(_frozen_shape(field) for field in option.fields) if option.fields is not None else None,
    )


def _declared_value_type(option: Mapping[str, Any]) -> str:
    """Return an option's value type as the catalogue declares it, for :func:`assert_catalogue_matches`.

    The catalogue declares a ``material`` option by name and access level only, since contract
    PR #10: its values are generated from ``materials.yaml``, and the request carries the material
    object. Such an option compares as :attr:`ValueType.MATERIAL`. Any other option without a
    ``value_type`` compares as ``"<missing>"``, so a catalogue that drops the key anywhere else
    fails T-CAT by name instead of being read as a material. This is the one place that reads the
    name as a type: the catalogue carries nothing else, and :func:`assert_catalogue_matches`
    asserts that the frozen table's material options carry this name.
    """
    declared = option.get("value_type")
    if declared is None and option.get("name") == CatalogueTable.MATERIAL:
        return ValueType.MATERIAL.value
    return str(declared) if declared is not None else "<missing>"

"""Every grant for insulation, windows or doors in the shipped catalogues states the limit of its programme.

`test_grant_technical_minimums.py` asks what one scheme per limit decides. Here all variants of a scheme are read, the
detached house's and the apartment's, this year's and the next one's: a variant that lost its limit pays for poor work.
"""

import json
import re
from pathlib import Path
from typing import Any, Iterator, List, Mapping, Tuple

import pytest

import hisim

pytestmark = pytest.mark.base


class GrantLimits:
    """The technical conditions of the schemes, read from the catalogue files."""

    U_VALUE = "achieved_u_value_in_watt_per_m2_per_kelvin"
    RESISTANCE = "layer_resistance_in_m2_kelvin_per_watt"
    #: The asset classes whose work changes the envelope's heat loss.
    ENVELOPE = re.compile("INSULATION|WINDOW|DOOR")
    #: The Irish schemes that ask for no limit: the state carries out the work itself, or lends the money.
    WITHOUT_LIMIT = ("IE_SEAI_WARMER_HOMES", "IE_HEULS_LOAN", "IE_SEAI_OSS_AIR_TIGHTNESS")

    @classmethod
    def leaves(cls, node: Any) -> Iterator[Mapping[str, Any]]:
        """Yield every condition on one field in a scheme."""
        if isinstance(node, Mapping):
            if "field" in node:
                yield node
        children = node.values() if isinstance(node, Mapping) else node if isinstance(node, list) else ()
        for child in children:
            yield from cls.leaves(child)

    @classmethod
    def of(cls, country: str) -> Mapping[str, List[Tuple[str, str, float]]]:
        """Return the limits of every scheme that pays for a part of the envelope: scheme id -> (attribute, operator, value)."""
        catalogue = json.loads((Path(hisim.__file__).parent / "subsidy_catalog" / f"{country}.json").read_text(encoding="utf-8"))
        return {
            scheme["id"]: [
                (leaf["field"].rsplit(".", 1)[-1], leaf["op"], leaf["value"])
                for leaf in cls.leaves(scheme) if leaf["field"].rsplit(".", 1)[-1] in (cls.U_VALUE, cls.RESISTANCE)
            ]
            for scheme in catalogue["schemes"]
            if any(cls.ENVELOPE.search(name) for name in scheme["applies_to"].get("asset_classes") or ()) and scheme["id"] not in cls.WITHOUT_LIMIT
        }

    @staticmethod
    def expected(scheme_id: str, table: Mapping[str, List[Tuple[str, str, float]]]) -> List[Tuple[str, str, float]]:
        """Return the entry of the one name in *table* the scheme's id starts with, the longest when several fit."""
        names = [name for name in table if scheme_id.startswith(name)]
        assert names, f"{scheme_id} is a grant for the envelope that this table does not know"
        return table[max(names, key=len)]


def test_every_irish_grant_asks_for_seais_u_value() -> None:
    """SEAI, Domestic Technical Standards and Specifications, clauses 6.2 to 6.6; the floor's lower one is beside new floor heating."""
    u_value = GrantLimits.U_VALUE
    table = {
        "IE_SEAI_ATTIC": [(u_value, "<=", 0.16)],
        "IE_SEAI_OSS_RAFTER": [(u_value, "<=", 0.20)],
        "IE_SEAI_CAVITY_WALL": [(u_value, "<=", 0.35)],
        "IE_SEAI_INTERNAL_WALL": [(u_value, "<=", 0.27)],
        "IE_SEAI_EXTERNAL_WALL": [(u_value, "<=", 0.27)],
        "IE_SEAI_OSS_FLOOR": [(u_value, "<=", 0.15), (u_value, "<=", 0.36)],
        "IE_SEAI_WINDOWS": [(u_value, "<=", 1.4)],
        "IE_SEAI_EXTERNAL_DOORS": [(u_value, "<=", 1.4)],
    }
    limits = GrantLimits.of("IE")

    assert limits == {scheme_id: GrantLimits.expected(scheme_id, table) for scheme_id in limits}
    assert len(limits) == 33


def test_every_dutch_grant_asks_for_the_isdes_value() -> None:
    """Article 4.5.2 of the regulation: the new layer's own R-value for insulation, the U-value for glass and doors."""
    layer, u_value = [(GrantLimits.RESISTANCE, ">=", 3.5)], GrantLimits.U_VALUE
    table = {
        "NL_ISDE_ROOF": layer,
        "NL_ISDE_ATTIC_FLOOR": layer,
        "NL_ISDE_FACADE": layer,
        "NL_ISDE_FLOOR": layer,
        "NL_ISDE_CAVITY_WALL": [(GrantLimits.RESISTANCE, ">=", 1.1)],
        "NL_ISDE_GLASS_NEW_FRAMES": [(u_value, "<=", 1.0)],
        "NL_ISDE_GLASS_HR": [(u_value, ">", 1.0), (u_value, "<=", 1.6)],
        "NL_ISDE_DOOR_1_0": [(u_value, "<=", 1.0)],
        "NL_ISDE_DOOR_1_5": [(u_value, ">", 1.0), (u_value, "<=", 1.5)],
    }
    limits = GrantLimits.of("NL")

    assert limits == {scheme_id: GrantLimits.expected(scheme_id, table) for scheme_id in limits}
    assert len(limits) == 36

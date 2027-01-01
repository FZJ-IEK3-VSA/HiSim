"""Every measure of the contract's catalogue has an English name in the cost engine's name tables.

A cost subject a measure created and that no cost row prices, e.g. the reader's quote for
``hot_water_tank_and_pipe_insulation``, is labelled after its measure in the input lists of `economics_result.json`
and `result.json` ("Hot water tank and pipe insulation, quoted price"). The contract names its measures by id only,
so HiSim's table (`hisim/economics/input_names.json`, table `measures`) holds one name per catalogue measure. The
cost engine may not import the translator, so the check that the two agree lives here.
"""

import pytest

from hisim.economics.input_labels import InputNames, NameTable
from hisim.renovisor.contract import ContractFiles

pytestmark = pytest.mark.base


def test_every_catalogue_measure_has_a_name_and_every_name_a_measure():
    """A new measure without a name fails here instead of failing the first document that lists its quote.

    A renamed or removed measure leaves no stale name behind.
    """
    catalogue = {measure["id"] for measure in ContractFiles.measures()["measures"]}
    named = set(InputNames.load().tables[NameTable.MEASURES])
    assert sorted(catalogue - named) == [], "catalogue measures without a name"
    assert sorted(named - catalogue) == [], "names of measures the catalogue does not have"

import sys, collections
from pathlib import Path
sys.path.insert(0, ".")
from hisim.renovisor.capabilities import ProbeSet, ProbeRunner
from hisim.renovisor.request import RequestError
runner = ProbeRunner(Path("energy_systems")); anchor = ProbeSet.anchor()
both = []; pvsum = collections.Counter()
for probe in ProbeSet.build():
    try: tr = runner.translate(probe.document(anchor))
    except RequestError: continue
    pv = {e.location.split(".")[-1]: e.value for e in tr.edits if e.location.startswith("components.PVSystem.config.")}
    if "share_of_maximum_pv_potential" in pv and pv.get("power_in_watt") not in (None,):
        both.append((probe.name, pv))
    batt = [e for e in tr.edits if e.location.startswith("variants.")]
    pvsum[(pv.get("power_in_watt") == 0, batt[0].value if batt else None)] += 1
print("share and power both written:", len(both))
for b in both[:10]: print("  ", b)
print("(pv pinned to 0, electricity_management):", dict(pvsum))

import importlib, pkgutil, inspect, collections, sys
import hisim.components as hc
from hisim.component import Component
from hisim.economics.facts import CostRelevance
seen={}
for m in pkgutil.walk_packages(hc.__path__, 'hisim.components.'):
    try: mod=importlib.import_module(m.name)
    except Exception as e: print('IMPORTFAIL',m.name,type(e).__name__); continue
    for n,c in inspect.getmembers(mod, inspect.isclass):
        if issubclass(c,Component) and c.__module__==mod.__name__:
            seen[f'{c.__module__}.{n}']=c
cnt=collections.Counter()
by=collections.defaultdict(list)
for k,c in sorted(seen.items()):
    r=c.__dict__.get('cost_relevance', getattr(c,'cost_relevance',None))
    cnt[str(r)]+=1; by[str(r)].append(k.split('.')[-1] + ('*' if hasattr(c,'get_cost_facts') and 'get_cost_facts' in c.__dict__ else ''))
print(cnt)
for r,l in by.items(): print(r, len(l), l)

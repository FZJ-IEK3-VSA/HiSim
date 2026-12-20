"""Prototype: derive a per-entry provenance rating from cash_flow_timeline.csv + cost_provenance.json.

Read-only. Usage: python rating_prototype.py <result dir> <sources.json>
"""
import csv, json, sys, collections
res, src_path = sys.argv[1], sys.argv[2]
sources = {s['id']: s for s in json.load(open(src_path))['sources']}
ledgers = json.load(open(f'{res}/cost_provenance.json'))

def record_class(rec):
    o = rec['origin']
    if o == 'SIMULATION_OUTPUT': return 'simulation'
    if o in ('CONFIG_OVERRIDE', 'REQUEST', 'SCENARIO_OVERLAY'): return 'request/override'
    if o in ('ENGINE_DEFAULT', 'IN_MEMORY_DEFINITION', 'LEGACY_MIGRATION_SHIM'): return 'other:' + o
    cls = set()
    for sid in rec['source_ids']:
        s = sources.get(sid)
        if s is None: cls.add('unknown-source'); continue
        if sid == 'src_ai_estimates': cls.add('ai')
        elif s['kind'] == 'EXPERT_ESTIMATE': cls.add('human-estimate')
        else: cls.add('human-sourced')
    return '+'.join(sorted(cls))

def entry_class(ids, recs):
    money = [record_class(recs[i]) for i in ids if recs[i]['origin'] != 'SIMULATION_OUTPUT']
    if not ids: return 'UNRATED (no provenance ids)'
    if not money: return 'simulation only'
    parts = set(p for m in money for p in m.split('+'))
    if parts == {'ai'}: return 'AI'
    if 'ai' in parts: return 'MIXED(' + '+'.join(sorted(parts)) + ')'
    return 'NO-AI(' + '+'.join(sorted(parts)) + ')'

rows = list(csv.DictReader(open(f'{res}/cash_flow_timeline.csv'), delimiter=';'))
for persp in ['brownfield_gross', 'macroeconomic', 'owner_monthly']:
    recs = ledgers[persp]['records']
    tot = collections.Counter(); cnt = collections.Counter(); cats = collections.defaultdict(set)
    for r in rows:
        if r['perspective'] != persp: continue
        ids = [int(x) for x in r['provenance_ids'].split()]
        c = entry_class(ids, recs)
        amt = abs(float(r['discounted_best_estimate']))
        tot[c] += amt; cnt[c] += 1; cats[c].add(r['category'])
    s = sum(tot.values())
    print(f'== {persp}: {sum(cnt.values())} entries, sum|PV best| = {s:,.0f} EUR')
    for c in sorted(tot, key=lambda k: -tot[k]):
        print(f'   {c:55s} entries={cnt[c]:4d} share|PV|={tot[c]/s:6.1%}  categories={sorted(cats[c])}')

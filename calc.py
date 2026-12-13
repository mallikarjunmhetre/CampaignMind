import csv, sqlite3

CASE = 'case_01'

for row in csv.DictReader(open('dataset/sample_marketing_requests.csv')):
    if row['case_id'] == CASE:
        req = row
as_of = req['as_of']
budget = float(req['budget_usd'])
limit = float(req['secondary_limit_pct'])
op = req['secondary_operator']
want_outcome = req['success_event']
want_secondary = req['secondary_metric']

con = sqlite3.connect('dataset/case_scopes.sqlite')
caps = {}
for scope, cap, eligible in con.execute('select scope_id, max_spend_usd, eligible from case_scopes where case_id = ?', (CASE,)):
    if eligible:
        caps[scope] = cap
scopes = list(caps)
ph = ','.join('?' * len(scopes))

con = sqlite3.connect('dataset/delivery_report.sqlite')
deliveries = {}
for d, scope, spend, ad, date in con.execute('select delivery_id, scope_id, spend_usd, ad_id, delivery_date from delivery_report where scope_id in (%s)' % ph, scopes):
    if date <= as_of:
        deliveries[d] = {'scope': scope, 'spend': spend, 'ad': ad}

con = sqlite3.connect('dataset/outcome_reports.sqlite')
orders = {}
for d, count in con.execute('select delivery_id, count from outcome_reports where event = ?', (want_outcome,)):
    orders[d] = count

con = sqlite3.connect('dataset/secondary_reports.sqlite')
secondary = {}
for d, num, den, reported in con.execute('select delivery_id, numerator, denominator, reported_on from secondary_reports where metric = ? order by reported_on', (want_secondary,)):
    if reported <= as_of:
        secondary[d] = (num, den)

con = sqlite3.connect('dataset/ad_limits.sqlite')
ad_caps = {}
for scope, ad, cap, eff in con.execute('select scope_id, ad_id, max_spend_usd, effective_on from ad_limits'):
    if eff <= as_of:
        ad_caps[(scope, ad)] = cap

good = []
for d, info in deliveries.items():
    num, den = secondary.get(d, (None, None))
    if num is None or not den:
        continue
    rate = num / den * 100
    passed = rate <= limit if op == '<=' else rate >= limit
    if not passed:
        continue
    o = orders.get(d, 0)
    if not o:
        continue
    good.append({'ad': info['ad'], 'scope': info['scope'], 'cost': info['spend'] / o})

good.sort(key=lambda x: x['cost'])
remaining = dict(caps)
left = budget
print('ad     scope      amount  cost/order')
for g in good:
    room = min(left, remaining[g['scope']])
    room = min(room, ad_caps.get((g['scope'], g['ad']), room))
    if room <= 0:
        continue
    print(g['ad'], g['scope'], round(room, 2), round(g['cost'], 2))
    remaining[g['scope']] -= room
    left -= room
print('unallocated', round(left, 2))
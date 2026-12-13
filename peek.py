import csv, sqlite3

CASE = 'case_01'

for row in csv.DictReader(open('dataset/sample_marketing_requests.csv')):
    if row['case_id'] == CASE:
        print('REQUEST')
        for k, v in row.items():
            print('  ', k, '=', v)
        as_of = row['as_of']

con = sqlite3.connect('dataset/case_scopes.sqlite')
print('\nMARKETS')
scopes = []
for r in con.execute('select scope_id, region, eligible, max_spend_usd from case_scopes where case_id = ?', (CASE,)):
    print('  ', r)
    scopes.append(r[0])

q = 'select delivery_id, scope_id, delivery_date, impressions, clicks, spend_usd, ad_id from delivery_report where scope_id in (%s)' % ','.join('?' * len(scopes))
con = sqlite3.connect('dataset/delivery_report.sqlite')
print('\nDELIVERIES')
dels = []
for r in con.execute(q, scopes):
    print('  ', r)
    dels.append(r[0])

q2 = 'select report_id, delivery_id, event, stage, count, reported_on, settles_on from outcome_reports where delivery_id in (%s)' % ','.join('?' * len(dels))
con = sqlite3.connect('dataset/outcome_reports.sqlite')
print('\nOUTCOMES')
for r in con.execute(q2, dels):
    print('  ', r)

q3 = 'select report_id, delivery_id, metric, numerator, denominator, reported_on, settles_on from secondary_reports where delivery_id in (%s)' % ','.join('?' * len(dels))
con = sqlite3.connect('dataset/secondary_reports.sqlite')
print('\nSECONDARY, cutoff is', as_of)
for r in con.execute(q3, dels):
    print('  ', r)
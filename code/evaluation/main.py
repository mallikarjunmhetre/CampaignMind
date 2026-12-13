"""
evaluation/main.py - grade your own output.csv, and write the report.

How to run it, from the folder that holds the contest repository:

    python3 code/evaluation/main.py

Optional arguments, if you want to grade something else:

    python3 code/evaluation/main.py output.csv dataset/marketing_requests.csv

What it does: reads your output.csv, reads the dataset, and checks every case on
the three things the challenge asks about - Evidence, Reasoning, Decision - plus
the file format. Then it writes code/evaluation/evaluation.md with one verdict
line per case, showing what each of the three checks found.

The file is in five short sections.
"""

import csv
import json
import os
import sqlite3
import sys

# ---------------------------------------------------------------------------
# SECTION 1 - Where things are, and small helpers
# ---------------------------------------------------------------------------

HERE = os.path.dirname(os.path.abspath(__file__))      # .../code/evaluation
ROOT = os.path.dirname(os.path.dirname(HERE))          # the repo root
DATASET = os.path.join(ROOT, "dataset")
REQUESTS = os.path.join(DATASET, "marketing_requests.csv")
OUTPUT = os.path.join(ROOT, "output.csv")
REPORT = os.path.join(HERE, "evaluation.md")

COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd",
           "decision_metrics_json", "creative_recommendations_json",
           "comparisons_json", "evidence_refs_json", "rationale"]

_CONNECTIONS = {}


def query(database, sql, args=()):
    """Run one query and return the rows as dictionaries."""
    if database not in _CONNECTIONS:
        path = os.path.join(DATASET, database + ".sqlite")
        connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        _CONNECTIONS[database] = connection
    return [dict(row) for row in _CONNECTIONS[database].execute(sql, args)]


def marks(count):
    """The ?,?,? part of an SQL IN (...) list."""
    return ",".join("?" * count)


def load_indexes():
    """Every real ID in the dataset, so a citation can be told from a typo."""
    index = {"scope": set(), "ad": set(), "delivery": set(), "outcome": set(),
             "secondary": set(), "limit": set(), "segment": set(), "test": set()}
    for row in query("case_scopes", "SELECT scope_id FROM case_scopes"):
        index["scope"].add(row["scope_id"])
    for row in query("ads", "SELECT ad_id FROM ads"):
        index["ad"].add(row["ad_id"])
    for row in query("delivery_report", "SELECT delivery_id FROM delivery_report"):
        index["delivery"].add(row["delivery_id"])
    for row in query("outcome_reports", "SELECT report_id FROM outcome_reports"):
        index["outcome"].add(row["report_id"])
    for row in query("secondary_reports", "SELECT report_id FROM secondary_reports"):
        index["secondary"].add(row["report_id"])
    for row in query("ad_limits", "SELECT limit_id FROM ad_limits"):
        index["limit"].add(row["limit_id"])
    for row in query("video_segment_metrics", "SELECT segment_report_id FROM video_segment_metrics"):
        index["segment"].add(row["segment_report_id"])
    for row in query("ab_tests", "SELECT DISTINCT comparison_id FROM ab_tests"):
        index["test"].add(row["comparison_id"])
    return index


def record_date(source_id):
    """When was this record published? None if it is not a dated record."""
    table, key, column = None, None, "reported_on"
    if source_id.startswith("outcome-report_"):
        table, key = "outcome_reports", "report_id"
    elif source_id.startswith("secondary-report_"):
        table, key = "secondary_reports", "report_id"
    elif source_id.startswith("ad-limit_"):
        table, key = "ad_limits", "limit_id"
    elif source_id.startswith("video-segment_"):
        table, key = "video_segment_metrics", "segment_report_id"
    elif source_id.startswith("delivery_"):
        table, key, column = "delivery_report", "delivery_id", "delivery_date"
    elif source_id.startswith("ab-test_"):
        table, key = "ab_tests", "comparison_id"
    if not table:
        return None
    rows = query(table, "SELECT %s AS published FROM %s WHERE %s = ?" % (column, table, key),
                 [source_id])
    return rows[0]["published"] if rows else None


# ---------------------------------------------------------------------------
# SECTION 2 - Work the numbers out again from the raw reports
# ---------------------------------------------------------------------------

def real_numbers(ad_id, scope_id, request):
    """Spend, outcomes and the secondary rate for one ad in one place.

    Everything here is recomputed from the delivery, outcome and secondary
    tables using the case's cutoff, so the check does not trust the CSV.
    """
    as_of = request["as_of"]
    deliveries = query("delivery_report",
                       "SELECT * FROM delivery_report WHERE ad_id = ? AND scope_id = ? "
                       "AND delivery_date <= ?", [ad_id, scope_id, as_of])
    ids = [d["delivery_id"] for d in deliveries]
    spend = sum(d["spend_usd"] for d in deliveries)
    if not ids:
        return {"spend": 0, "outcomes": 0, "rate": None, "settled": False, "cost": None}

    outcomes = 0
    rows = query("outcome_reports",
                 "SELECT * FROM outcome_reports WHERE delivery_id IN (%s) AND event = ? "
                 "AND stage = 'outcome' AND reported_on <= ? ORDER BY reported_on"
                 % marks(len(ids)), ids + [request["success_event"], as_of])
    newest = {}
    for row in rows:
        newest[row["delivery_id"]] = row
    for row in newest.values():
        if row["count"] is not None:
            outcomes += row["count"]

    bad = reviewed = 0
    settled = False
    rows = query("secondary_reports",
                 "SELECT * FROM secondary_reports WHERE delivery_id IN (%s) AND metric = ? "
                 "AND reported_on <= ? ORDER BY reported_on" % marks(len(ids)),
                 ids + [request["secondary_metric"], as_of])
    newest = {}
    for row in rows:
        newest[row["delivery_id"]] = row
    for row in newest.values():
        if row["numerator"] is None:
            continue
        bad += row["numerator"]
        reviewed += row["denominator"]
        settled = True

    return {"spend": round(spend, 2), "outcomes": outcomes,
            "rate": round(100.0 * bad / reviewed, 2) if reviewed else None,
            "settled": settled,
            "cost": round(spend / outcomes, 2) if outcomes else None}


# ---------------------------------------------------------------------------
# SECTION 3 - Check one case on the three dimensions
# ---------------------------------------------------------------------------

def check_case(request, row, index):
    """Return a dict with one list of problems per check.

    An empty list means that check passed. The keys are the column names used
    in the report: Format, Evidence, Reasoning, Decision.
    """
    found = {"Format": [], "Evidence": [], "Reasoning": [], "Decision": []}
    budget = float(request["budget_usd"])
    as_of = request["as_of"]
    limit = float(request["secondary_limit_pct"])
    operator = request["secondary_operator"]

    # --- Format: does the row look like the contract? ----------------------
    try:
        allocations = json.loads(row["allocations_json"])
        metrics = json.loads(row["decision_metrics_json"])
        creative = json.loads(row["creative_recommendations_json"])
        comparisons = json.loads(row["comparisons_json"])
        evidence = json.loads(row["evidence_refs_json"])
        unallocated = float(row["unallocated_budget_usd"])
    except (TypeError, ValueError) as error:
        found["Format"].append("a JSON cell does not parse (%s)" % error)
        return found
    for name, cell in (("allocations_json", allocations),
                       ("decision_metrics_json", metrics),
                       ("creative_recommendations_json", creative),
                       ("comparisons_json", comparisons),
                       ("evidence_refs_json", evidence)):
        if not isinstance(cell, list) or not all(isinstance(x, dict) for x in cell):
            found["Format"].append("%s is not a list of objects" % name)
    if not str(row["rationale"]).strip():
        found["Format"].append("rationale is empty")

    # --- Evidence: real records only, and nothing from after the cutoff ----
    if len(evidence) < 2:
        found["Evidence"].append("only %d evidence refs" % len(evidence))
    for entry in evidence:
        source_id = entry.get("source_id")
        if not entry.get("detail"):
            found["Evidence"].append("evidence %s has no detail" % source_id)
        known = (source_id == request["case_id"] or source_id in index["scope"]
                 or source_id in index["ad"] or source_id in index["delivery"]
                 or source_id in index["outcome"] or source_id in index["secondary"]
                 or source_id in index["limit"] or source_id in index["segment"]
                 or source_id in index["test"])
        if not known:
            found["Evidence"].append("evidence %s does not exist in the dataset" % source_id)
            continue
        dated = record_date(source_id)
        if dated and dated > as_of:
            found["Evidence"].append("evidence %s is dated %s, after the %s cutoff"
                                     % (source_id, dated, as_of))

    # --- Reasoning: do the numbers match the records behind them? ---------
    metric_rows = {}
    for entry in metrics:
        key = (entry.get("ad_variant_id"), (entry.get("scope") or {}).get("scope_id"))
        metric_rows[key] = entry
    for (ad_id, scope_id), entry in metric_rows.items():
        real = real_numbers(ad_id, scope_id, request)
        reported_spend = entry.get("spend_usd")
        if reported_spend is not None and abs(reported_spend - real["spend"]) > 0.02:
            found["Reasoning"].append("%s in %s reports %s of spend, the data says %s"
                                      % (ad_id, scope_id, reported_spend, real["spend"]))
        reported_outcomes = entry.get("qualifying_outcomes")
        if reported_outcomes is not None and reported_outcomes != real["outcomes"]:
            found["Reasoning"].append("%s in %s reports %s outcomes, the data says %s"
                                      % (ad_id, scope_id, reported_outcomes, real["outcomes"]))
        primary = entry.get("primary") or {}
        if primary.get("name") == "cost_per_outcome" and primary.get("value") is not None:
            if real["cost"] is not None and abs(primary["value"] - real["cost"]) > 0.02:
                found["Reasoning"].append("%s in %s reports %s per outcome, the data says %s"
                                          % (ad_id, scope_id, primary["value"], real["cost"]))
        reported_rate = (entry.get("secondary") or {}).get("value")
        if reported_rate is not None and real["rate"] is not None:
            if abs(reported_rate - real["rate"]) > 0.02:
                found["Reasoning"].append("%s in %s reports a secondary rate of %s, the data "
                                          "says %s" % (ad_id, scope_id, reported_rate, real["rate"]))

    # Creative and comparisons must point at things that exist.
    for entry in creative:
        if entry.get("ad_variant_id") and entry["ad_variant_id"] not in index["ad"]:
            found["Reasoning"].append("creative recommendation names unknown ad %s"
                                      % entry["ad_variant_id"])
        if not entry.get("proposed_change"):
            found["Reasoning"].append("creative recommendation for %s has no proposed change"
                                      % entry.get("ad_variant_id"))
        source_id = entry.get("source_id") or ""
        if source_id.startswith("video-segment_"):
            if source_id not in index["segment"]:
                found["Reasoning"].append("creative timestamp source %s does not exist" % source_id)
            elif (record_date(source_id) or "") > as_of:
                found["Reasoning"].append("creative source %s is dated after the cutoff" % source_id)
    for entry in comparisons:
        status = entry.get("status")
        if status == "analyzed":
            if entry.get("comparison_id") not in index["test"]:
                found["Reasoning"].append("comparison %s is not in ab_tests"
                                          % entry.get("comparison_id"))
            elif not entry.get("finding"):
                found["Reasoning"].append("analyzed comparison %s has no finding"
                                          % entry.get("comparison_id"))
        elif status == "proposed":
            for field in ("arms", "varied", "held_fixed", "decision_rule"):
                if not entry.get(field):
                    found["Reasoning"].append("proposed comparison is missing %s" % field)
        else:
            found["Reasoning"].append("comparison has an unknown status %r" % status)

    # --- Decision: money inside the limits, nothing funded that fails ------
    total = 0.0
    per_scope = {}
    per_ad = {}
    for entry in allocations:
        ad_id = entry.get("ad_variant_id")
        scope_id = (entry.get("scope") or {}).get("scope_id")
        amount = entry.get("allocation_usd")
        if not isinstance(amount, (int, float)) or amount <= 0:
            found["Decision"].append("allocation for %s has no positive amount" % ad_id)
            continue
        total += amount
        per_scope[scope_id] = per_scope.get(scope_id, 0) + amount
        per_ad[(scope_id, ad_id)] = per_ad.get((scope_id, ad_id), 0) + amount

        ad = query("ads", "SELECT * FROM ads WHERE ad_id = ?", [ad_id])
        if not ad:
            found["Decision"].append("unknown ad %s" % ad_id)
        elif ad[0]["campaign_id"] != request["campaign_id"] or ad[0]["ad_source"] != "campaign":
            found["Decision"].append("%s is not a client ad in this campaign" % ad_id)

        scope = query("case_scopes", "SELECT * FROM case_scopes WHERE scope_id = ?", [scope_id])
        if not scope:
            found["Decision"].append("unknown scope %s" % scope_id)
        elif scope[0]["case_id"] != request["case_id"]:
            found["Decision"].append("scope %s belongs to another case" % scope_id)
        elif not scope[0]["eligible"]:
            found["Decision"].append("scope %s is not eligible for booking" % scope_id)

    if total > budget + 0.01:
        found["Decision"].append("allocations %.2f exceed the %.2f budget" % (total, budget))
    if abs(total + unallocated - budget) > 0.011:
        found["Decision"].append("unallocated %.2f does not reconcile (budget %.2f, allocated "
                                 "%.2f)" % (unallocated, budget, total))
    for scope_id, spent in per_scope.items():
        scope = query("case_scopes", "SELECT max_spend_usd FROM case_scopes WHERE scope_id = ?",
                      [scope_id])
        cap = scope[0]["max_spend_usd"] if scope else None
        if cap is not None and spent > cap + 0.01:
            found["Decision"].append("%s is over its market cap (%.2f > %.2f)"
                                     % (scope_id, spent, cap))
    for (scope_id, ad_id), spent in per_ad.items():
        limits = query("ad_limits", "SELECT * FROM ad_limits WHERE scope_id = ? AND ad_id = ? "
                                    "AND reported_on <= ? ORDER BY reported_on",
                       [scope_id, ad_id, as_of])
        caps = [l["max_spend_usd"] for l in limits if l["max_spend_usd"] is not None]
        if caps and spent > caps[-1] + 0.01:
            found["Decision"].append("%s in %s is over its signed cap (%.2f > %.2f)"
                                     % (ad_id, scope_id, spent, caps[-1]))

    for (scope_id, ad_id), _spent in per_ad.items():
        entry = metric_rows.get((ad_id, scope_id))
        if not entry:
            found["Decision"].append("funded %s in %s has no decision metric row"
                                     % (ad_id, scope_id))
            continue
        real = real_numbers(ad_id, scope_id, request)
        if not real["settled"]:
            found["Decision"].append("%s in %s has no settled secondary result"
                                     % (ad_id, scope_id))
            continue
        passes = real["rate"] <= limit if operator == "<=" else real["rate"] >= limit
        if not passes:
            found["Decision"].append("%s in %s fails the secondary limit (%s)"
                                     % (ad_id, scope_id, real["rate"]))
        if (entry.get("secondary") or {}).get("meets_limit") is False:
            found["Decision"].append("%s in %s is marked as missing the limit but is funded"
                                     % (ad_id, scope_id))
    return found


# ---------------------------------------------------------------------------
# SECTION 4 - Write the report
# ---------------------------------------------------------------------------

def write_report(results, requests_path, output_path):
    """results is a list of (case_id, verdict, found-dict)."""
    passed = sum(1 for _, verdict, _ in results if verdict == "PASS")
    failed = len(results) - passed

    lines = []
    lines.append("# Evaluation report\n")
    lines.append("Graded `%s` against `%s`, one verdict per scored case.\n"
                 % (os.path.basename(output_path), os.path.basename(requests_path)))
    lines.append("## What each column means\n")
    lines.append("- **Evidence.** Did the plan cite records that exist, from this case's own "
                 "placements, and none published after the case's `as_of` cutoff?")
    lines.append("- **Reasoning.** Do the numbers in the plan match the records behind them? "
                 "Spend, qualifying outcomes, cost per outcome and the secondary rate are all "
                 "recomputed from the delivery, outcome and secondary tables and compared. "
                 "Creative and comparison entries must point at real ads, real video segments "
                 "and real comparisons.")
    lines.append("- **Decision.** Do the allocations plus the unallocated amount equal the "
                 "budget; is every funded placement eligible and inside its market cap and any "
                 "signed ad cap; and does every funded ad have a settled secondary result "
                 "inside the client's limit?")
    lines.append("- **Format.** Do the eight columns exist, does every `_json` cell parse into a "
                 "list of objects, and is the rationale not empty?")
    lines.append("- **Verdict.** PASS when every check is clean, FAIL otherwise, with the reason "
                 "written in the cell that failed.\n")
    lines.append("## Summary\n")
    lines.append("| Verdict | Cases |")
    lines.append("| --- | --- |")
    lines.append("| PASS | %d |" % passed)
    lines.append("| FAIL | %d |" % failed)
    lines.append("")

    # The most common failure reasons, so the fix is obvious.
    reasons = {}
    for _, _, found in results:
        for dimension, problems in found.items():
            for problem in problems:
                key = (dimension, problem.split("(")[0].split(":")[0][:70])
                reasons[key] = reasons.get(key, 0) + 1
    if reasons:
        lines.append("### Most common findings\n")
        for (dimension, problem), count in sorted(reasons.items(), key=lambda x: -x[1])[:8]:
            lines.append("- **%s**, %d cases: %s" % (dimension, count, problem.strip()))
        lines.append("")

    lines.append("## Verdict per scored case\n")
    lines.append("| case_id | verdict | Format | Evidence | Reasoning | Decision |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for case_id, verdict, found in results:
        cells = []
        for dimension in ("Format", "Evidence", "Reasoning", "Decision"):
            problems = found[dimension]
            cells.append("OK" if not problems
                         else "; ".join(problems)[:220].replace("|", "/"))
        lines.append("| %s | %s | %s | %s | %s | %s |"
                     % (case_id, verdict, cells[0], cells[1], cells[2], cells[3]))
    lines.append("")

    with open(REPORT, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines))
    return passed, failed


# ---------------------------------------------------------------------------
# SECTION 5 - Run it
# ---------------------------------------------------------------------------

def main():
    output_path = sys.argv[1] if len(sys.argv) > 1 else OUTPUT
    requests_path = sys.argv[2] if len(sys.argv) > 2 else REQUESTS

    if not os.path.isdir(DATASET):
        print("I cannot find the dataset folder here.")
        print("Run this from the contest repository root, where dataset/ lives.")
        return
    if not os.path.exists(output_path):
        print("I cannot find %s." % output_path)
        print("Run the agent first: python3 code/main.py")
        return

    with open(requests_path, newline="", encoding="utf-8") as handle:
        requests = list(csv.DictReader(handle))
    with open(output_path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        rows = {r["case_id"]: r for r in reader}

    print("Read %d requests and %d plans." % (len(requests), len(rows)))
    if header != COLUMNS:
        print("The CSV header is not the required eight columns.")
        print("  found: %s" % header)

    index = load_indexes()
    results = []
    for number, request in enumerate(requests, start=1):
        row = rows.get(request["case_id"])
        if row is None:
            results.append((request["case_id"], "FAIL",
                            {"Format": ["no row in output.csv"], "Evidence": [],
                             "Reasoning": [], "Decision": []}))
            continue
        found = check_case(request, row, index)
        broken = any(found.values())
        results.append((request["case_id"], "FAIL" if broken else "PASS", found))
        if number % 100 == 0:
            print("  checked %d of %d..." % (number, len(requests)))

    extra = [case_id for case_id in rows
             if case_id not in {r["case_id"] for r in requests}]
    if extra:
        print("Warning: %d rows are not in the request file (for example %s)"
              % (len(extra), extra[0]))

    passed, failed = write_report(results, requests_path, output_path)
    print("")
    print("PASS %d   FAIL %d" % (passed, failed))
    print("Wrote %s" % os.path.relpath(REPORT, ROOT))
    if failed:
        print("Open the report and read the FAIL rows first.")


if __name__ == "__main__":
    main()

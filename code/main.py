"""
main.py - turn all 500 requests into output.csv.

How to run it, from the folder that holds the contest repository:

    python3 main.py

To try it on the 37 worked samples instead of the 500 scored requests:

    python3 main.py dataset/sample_marketing_requests.csv

What it needs: the dataset/ folder that came with the repository, sitting next
to this file. Nothing else. No packages, no internet, no API keys.

The whole job, in one sentence: for each request, work out which ads are allowed
and cheap, then spend the budget on the best ones without breaking the client's
second rule, and write down what is left.

The file is in seven sections. Read them in order; each one is short.
"""

import csv
import json
import os
import re
import sqlite3
import sys

# ---------------------------------------------------------------------------
# SECTION 1 - Settings
# ---------------------------------------------------------------------------

DATASET = "dataset"                                   # where the data lives
REQUESTS = os.path.join(DATASET, "marketing_requests.csv")
OUTPUT = "output.csv"                                 # what we write
# Where the per-case trace files go. Relative, so it works when you run
# python code/main.py from the repository root.
TRACES = os.path.join("code", "traces")

# The eight columns the contest requires, in this exact order.
COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd",
           "decision_metrics_json", "creative_recommendations_json",
           "comparisons_json", "evidence_refs_json", "rationale"]

# ---------------------------------------------------------------------------
# SECTION 2 - Small helpers
# ---------------------------------------------------------------------------

_CONNECTIONS = {}


def query(database, sql, args=()):
    """Run one SQL query and return the rows as plain dictionaries.

    The eight tables live in eight separate .sqlite files, so we open each file
    once and keep the connection in a dictionary. Opening it again for every
    query would still work, just slower.
    """
    if database not in _CONNECTIONS:
        path = os.path.join(DATASET, database + ".sqlite")
        connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        _CONNECTIONS[database] = connection
    return [dict(row) for row in _CONNECTIONS[database].execute(sql, args)]


def money(value):
    """$6 -> '$6', $6.5 -> '$6.5', None -> '?'."""
    if value is None:
        return "?"
    text = ("%.2f" % value).rstrip("0").rstrip(".")
    return "$" + text


def percent(value):
    """3.3333 -> '3.33%'. Used only inside sentences."""
    if value is None:
        return "?"
    return ("%.2f" % value).rstrip("0").rstrip(".") + "%"


def marks(count):
    """Build the ?,?,? part of an SQL IN (...) list."""
    return ",".join("?" * count)


def clock(milliseconds):
    """Milliseconds -> a video timestamp like 00:03 or 00:07.8."""
    total = milliseconds / 1000.0
    minutes = int(total // 60)
    seconds = total - minutes * 60
    if abs(seconds - round(seconds)) < 0.05:
        return "%02d:%02d" % (minutes, int(round(seconds)))
    return "%02d:%04.1f" % (minutes, seconds)


# ---------------------------------------------------------------------------
# SECTION 3 - Load the evidence for one request
# ---------------------------------------------------------------------------

def load_case(request):
    """Collect every record this request is allowed to see.

    The one rule that matters most is the cutoff: `as_of`. A report dated after
    that day does not exist for this decision, even if it is sitting in the
    file. So every query below carries `reported_on <= as_of` or
    `delivery_date <= as_of`.
    """
    as_of = request["as_of"]

    # 3a. Where may this client run? Each place has a spend cap and an
    # eligibility flag. Ineligible places are kept so we can explain them.
    scopes = query("case_scopes",
                   "SELECT * FROM case_scopes WHERE case_id = ?", [request["case_id"]])
    scope_ids = [s["scope_id"] for s in scopes]

    # 3b. What actually ran, before the cutoff? One row = one ad, in one
    # place, on one day, with its impressions, clicks and spend.
    deliveries = []
    if scope_ids:
        deliveries = query("delivery_report",
                           "SELECT * FROM delivery_report WHERE scope_id IN (%s) "
                           "AND delivery_date <= ? ORDER BY delivery_date, ad_id"
                           % marks(len(scope_ids)),
                           scope_ids + [as_of])
    delivery_ids = [d["delivery_id"] for d in deliveries]

    # 3c. The ad catalogue for this client: the copy, the button, the media.
    ads = {a["ad_id"]: a for a in
           query("ads", "SELECT * FROM ads WHERE campaign_id = ?", [request["campaign_id"]])}

    # 3d. Outcomes: how many real results each delivery produced, using the
    # client's own success_event. Keep the newest report per delivery.
    # A row with no count but a `settles_on` date means "still coming".
    outcomes = {}
    if delivery_ids:
        rows = query("outcome_reports",
                     "SELECT * FROM outcome_reports WHERE delivery_id IN (%s) "
                     "AND event = ? AND stage = 'outcome' AND reported_on <= ? "
                     "ORDER BY reported_on" % marks(len(delivery_ids)),
                     delivery_ids + [request["success_event"], as_of])
        for row in rows:
            outcomes[row["delivery_id"]] = row

    # 3e. The second number: the one the client must not break. Same rules.
    secondary = {}
    if delivery_ids:
        rows = query("secondary_reports",
                     "SELECT * FROM secondary_reports WHERE delivery_id IN (%s) "
                     "AND metric = ? AND reported_on <= ? ORDER BY reported_on"
                     % marks(len(delivery_ids)),
                     delivery_ids + [request["secondary_metric"], as_of])
        for row in rows:
            secondary[row["delivery_id"]] = row

    # 3f. Signed caps on a particular ad in a particular place.
    limits = {}
    if scope_ids:
        rows = query("ad_limits",
                     "SELECT * FROM ad_limits WHERE scope_id IN (%s) "
                     "AND reported_on <= ? ORDER BY reported_on" % marks(len(scope_ids)),
                     scope_ids + [as_of])
        for row in rows:
            limits[(row["scope_id"], row["ad_id"])] = row

    # 3g. Finished comparisons and video segment numbers, if this case has any.
    tests = []
    segments = []
    if delivery_ids:
        tests = query("ab_tests",
                      "SELECT * FROM ab_tests WHERE delivery_id IN (%s) "
                      "AND reported_on <= ? ORDER BY comparison_id, arm_id"
                      % marks(len(delivery_ids)), delivery_ids + [as_of])
        segments = query("video_segment_metrics",
                         "SELECT * FROM video_segment_metrics WHERE delivery_id IN (%s) "
                         "AND reported_on <= ? ORDER BY segment_start_ms"
                         % marks(len(delivery_ids)), delivery_ids + [as_of])

    return {"request": request, "scopes": scopes, "deliveries": deliveries,
            "ads": ads, "outcomes": outcomes, "secondary": secondary,
            "limits": limits, "tests": tests, "segments": segments}


# ---------------------------------------------------------------------------
# SECTION 4 - The two numbers for every ad in every place
# ---------------------------------------------------------------------------

def money_per_outcome(request, ad_id, limit_row):
    """What one outcome is worth, for net-value requests.

    It is written in one of three places: the request row itself, the question
    text ("$22 per qualifying unit for ad_09"), or the signed note that comes
    with the ad limit. The note has a decoy: a later "next-cycle" revision that
    says it is not approved for this booking, so we skip that one.
    """
    value = str(request.get("outcome_value_usd") or "").strip()
    if value:
        return float(value)
    for amount, found_ad in re.findall(r"\$([0-9]+(?:\.[0-9]+)?)[^$]{0,60}?(ad_\d+)",
                                       request["question"]):
        if found_ad == ad_id:
            return float(amount)
    if limit_row and limit_row.get("reason"):
        reason = limit_row["reason"]
        if "not approved" not in reason.lower():
            found = re.search(r"[Cc]ontribution is \$([0-9]+(?:\.[0-9]+)?)", reason)
            if found:
                return float(found.group(1))
    return None


def build_candidates(case):
    """One row per ad per place, with spend, outcomes and both rates."""
    request = case["request"]
    limit = float(request["secondary_limit_pct"])
    operator = request["secondary_operator"]
    incentive = str(request.get("incentive_cost_usd") or "").strip()
    incentive = float(incentive) if incentive else 0.0
    reservation = ("reservation" in request["question"].lower()
                   or "full-budget alternative" in request["question"].lower())
    scope_by_id = {s["scope_id"]: s for s in case["scopes"]}

    # Group the delivery rows by (ad, place). A place can have more than one
    # delivery row, so we add the numbers up before comparing anything.
    groups = {}
    for row in case["deliveries"]:
        groups.setdefault((row["ad_id"], row["scope_id"]), []).append(row)

    candidates = []
    for (ad_id, scope_id), rows in groups.items():
        scope = scope_by_id[scope_id]
        spend = sum(r["spend_usd"] for r in rows)

        # 4a. Add up the outcomes. No count yet + a settles_on date = pending.
        orders = 0
        outcome_status = "unavailable"
        outcome_reports = []
        for row in rows:
            report = case["outcomes"].get(row["delivery_id"])
            if not report:
                continue
            outcome_reports.append(report["report_id"])
            if report["count"] is not None:
                orders += report["count"]
                outcome_status = "confirmed"
            elif report.get("settles_on") and outcome_status != "confirmed":
                outcome_status = "pending"

        # 4b. Pool the second number: bad count over reviewed count.
        bad = reviewed = 0
        secondary_status = "unavailable"
        secondary_reports = []
        for row in rows:
            report = case["secondary"].get(row["delivery_id"])
            if not report:
                continue
            secondary_reports.append(report["report_id"])
            if report["numerator"] is not None and report["denominator"]:
                bad += report["numerator"]
                reviewed += report["denominator"]
                secondary_status = "confirmed"
            elif report.get("settles_on") and secondary_status != "confirmed":
                secondary_status = "pending"

        rate = round(100.0 * bad / reviewed, 2) if reviewed else None
        if rate is None and secondary_status == "confirmed":
            secondary_status = "unavailable"
        meets = None
        if rate is not None:
            meets = rate <= limit if operator == "<=" else rate >= limit

        # 4c. Cost per outcome, and net value when the client thinks in money.
        limit_row = case["limits"].get((scope_id, ad_id))
        ad_cap = limit_row["max_spend_usd"] if limit_row else None
        cost = round(spend / orders, 2) if orders else None
        value = money_per_outcome(request, ad_id, limit_row)
        net = None
        if value is not None and orders:
            if reservation and spend and ad_cap:
                # A reservation buys a fixed block, so project whole outcomes
                # at the historical rate and subtract the block's price.
                projected = int(ad_cap * orders / spend)
                net = round(projected * (value - incentive) - ad_cap, 2)
            else:
                net = round(orders * (value - incentive) - spend, 2)

        candidates.append({
            "ad_id": ad_id, "scope_id": scope_id,
            "place": scope.get("region") or scope.get("country"),
            "eligible": bool(scope["eligible"]),
            "scope_cap": scope["max_spend_usd"],
            "ad_cap": ad_cap,
            "limit_id": limit_row["limit_id"] if limit_row else None,
            "spend": round(spend, 2),
            "orders": orders,
            "outcome_status": outcome_status,
            "outcome_reports": outcome_reports,
            "bad": bad if reviewed else None,
            "reviewed": reviewed if reviewed else None,
            "rate": rate,
            "secondary_status": secondary_status,
            "secondary_reports": secondary_reports,
            "meets": meets,
            "cost": cost,
            "net": net,
            "delivery_ids": [r["delivery_id"] for r in rows],
            "ad": case["ads"].get(ad_id, {}),
        })
    return candidates


# ---------------------------------------------------------------------------
# SECTION 5 - Who gets the money
# ---------------------------------------------------------------------------

def rank_key(objective):
    """Lower is better. This is the client's objective, written as a sort."""
    # The last two parts of each key are only tie-breaks, so that two ads with
    # identical numbers are always ordered the same way, run after run.
    if objective == "net_value":
        # More net value per dollar of spend is better.
        return lambda c: (-(c["net"] / c["spend"] if c["spend"] else 0),
                          c["scope_id"], c["ad_id"])
    if objective == "max_confirmed_outcomes":
        # More outcomes is better.
        return lambda c: (-c["orders"], c["scope_id"], c["ad_id"])
    # Cheapest cost per outcome is better.
    return lambda c: ((c["cost"] if c["cost"] is not None else 1e9),
                      c["scope_id"], c["ad_id"])


def allocate(case, candidates):
    """Spend the budget. Returns (what was funded, money left over).

    Three rules, in order:
      1. Only places marked eligible, and only ads with settled results that
         are inside the client's limit. A pending result is never funded.
      2. Best ad first, according to the objective.
      3. Give it as much as the smallest of these allows: money left, the
         place's cap, the ad's own signed cap.
    """
    request = case["request"]
    budget = float(request["budget_usd"])
    left = budget

    # Room left in each place. No stated cap means only the budget limits us.
    room = {}
    for scope in case["scopes"]:
        if not scope["eligible"]:
            continue
        cap = scope["max_spend_usd"]
        if cap is None:
            room[scope["scope_id"]] = float("inf")
        elif cap > 0:
            room[scope["scope_id"]] = float(cap)

    allowed = []
    for c in candidates:
        if not c["eligible"] or c["orders"] <= 0 or c["meets"] is not True:
            continue
        # A reservation with no positive net value is not worth taking.
        if request["objective"] == "net_value" and c["net"] is not None and c["net"] <= 0:
            continue
        allowed.append(c)
    allowed.sort(key=rank_key(request["objective"]))

    funded = []
    for c in allowed:
        amount = min(left, room.get(c["scope_id"], 0.0))
        if c["ad_cap"] is not None:
            amount = min(amount, float(c["ad_cap"]))
        amount = int(amount)                     # whole dollars, never over a cap
        if amount < 5:                           # too small to be a real booking
            continue
        funded.append({"candidate": c, "amount": amount})
        left -= amount
        room[c["scope_id"]] = room.get(c["scope_id"], 0.0) - amount
    return funded, round(left, 2)


# ---------------------------------------------------------------------------
# SECTION 6 - The eight columns
# ---------------------------------------------------------------------------

def column_allocations(funded):
    return [{"ad_variant_id": f["candidate"]["ad_id"],
             "scope": {"scope_id": f["candidate"]["scope_id"]},
             "allocation_usd": f["amount"]} for f in funded]


def column_metrics(request, candidates, funded):
    """The numbers that justify the plan, funded ads first.

    One simplification: the full build lists up to twelve rows per case. This
    version lists the funded ones plus the closest rejected ones, which is what
    a reader needs, and keeps the cell small.
    """
    funded_keys = {(f["candidate"]["ad_id"], f["candidate"]["scope_id"]) for f in funded}
    rows = [f["candidate"] for f in funded]
    others = [c for c in candidates if c["eligible"]
              and (c["ad_id"], c["scope_id"]) not in funded_keys]
    others.sort(key=lambda c: (c["cost"] if c["cost"] is not None else 1e9))
    rows += others[:max(0, 8 - len(rows))]

    out = []
    for c in rows:
        if request["objective"] == "net_value":
            primary = {"name": "net_value", "unit": "USD", "value": c["net"],
                       "status": "confirmed" if c["net"] is not None else "pending"}
        elif request["objective"] == "max_confirmed_outcomes":
            primary = {"name": "max_confirmed_outcomes", "unit": "count",
                       "value": c["orders"] if c["outcome_status"] == "confirmed" else None,
                       "status": c["outcome_status"]}
        else:
            primary = {"name": "cost_per_outcome", "unit": "USD", "value": c["cost"],
                       "status": c["outcome_status"] if c["cost"] is not None else "pending"}
        out.append({
            "ad_variant_id": c["ad_id"],
            "scope": {"scope_id": c["scope_id"]},
            "spend_usd": c["spend"],
            "qualifying_outcomes": c["orders"] if c["outcome_status"] == "confirmed" else None,
            "primary": primary,
            "secondary": {"name": request["secondary_metric"], "unit": "percent",
                          "value": c["rate"], "numerator": c["bad"],
                          "denominator": c["reviewed"], "status": c["secondary_status"],
                          "limit": float(request["secondary_limit_pct"]),
                          "operator": request["secondary_operator"],
                          "meets_limit": c["meets"]},
        })
    return out


def column_creative(case, funded, candidates):
    """What to keep or change in the creative, with the evidence for it.

    Simplification, stated plainly: this version recommends a video edit from
    the measured timestamp windows, and otherwise recommends keeping the
    winning line of copy. The full build can also borrow a line from a peer ad;
    that branch is not here because it needs a judgement call about whether the
    two offers are comparable.
    """
    pick = funded[0]["candidate"] if funded else None
    if pick is None:
        booked = [c for c in candidates if c["eligible"] and c["orders"]]
        booked.sort(key=lambda c: (c["cost"] if c["cost"] is not None else 1e9))
        pick = booked[0] if booked else None
    if pick is None:
        return []

    # Video: pick the one-second-or-so window with the most clicks per 100
    # people still watching, and only recommend it if it clearly beats the
    # opening. Timestamps count from the start of the original video.
    mine = [s for s in case["segments"] if s["delivery_id"] in pick["delivery_ids"]]
    if mine:
        opener = min(mine, key=lambda s: s["segment_start_ms"])
        opener_rate = (100.0 * (opener["cta_clicks"] or 0) / opener["playbacks_at_start"]
                       if opener["playbacks_at_start"] else 0.0)
        scored = []
        for s in mine:
            starts = s["playbacks_at_start"] or 0
            clicks = s["cta_clicks"] or 0
            scored.append(((100.0 * clicks / starts) if starts else 0.0, clicks, starts, s))
        scored.sort(key=lambda t: (-t[0], t[3]["segment_start_ms"]))
        best = scored[0]
        if best[3]["segment_start_ms"] == opener["segment_start_ms"] and len(scored) > 1:
            best = scored[1]
        if best[1] >= 5 and (opener_rate == 0 or best[0] >= opener_rate * 1.5):
            window = "%s-%s" % (clock(best[3]["segment_start_ms"]),
                                clock(best[3]["segment_end_ms"]))
            return [{
                "ad_variant_id": pick["ad_id"],
                "element": "video opening",
                "reference": window,
                "proposed_change": "Open on the %s segment of this cut instead of the "
                                   "current opening." % window,
                "reason": "That window drew %d CTA clicks from %d playbacks at its start, "
                          "or %.2f per 100, against %.2f per 100 across the opening."
                          % (best[1], best[2], best[0], opener_rate),
                "source_id": best[3]["segment_report_id"],
            }]

    # Otherwise: keep the line that is already attached to the funded ad.
    copy = (pick["ad"].get("ad_copy") or "").strip()
    if not copy:
        return []
    first_line = re.split(r"(?<=[.!?])\s+", copy)[0]
    return [{
        "ad_variant_id": pick["ad_id"],
        "element": "primary copy",
        "reference": first_line,
        "proposed_change": "Keep this line and test a shorter opening that leads with the "
                           "offer before the question.",
        "reason": "This copy sits on the funded placement at %s per outcome; changing only "
                  "the opening keeps the rest comparable." % money(pick["cost"]),
        "source_id": pick["ad_id"],
    }]


def column_comparisons(case, funded):
    """A finished comparison if the data has one, plus a test when asked."""
    request = case["request"]
    out = []

    # A finished test: group its rows by comparison, then report each arm.
    by_comparison = {}
    for row in case["tests"]:
        by_comparison.setdefault(row["comparison_id"], []).append(row)
    for comparison_id in sorted(by_comparison):
        arms = by_comparison[comparison_id]
        pieces = []
        passing = []
        for arm in arms:
            # Find the candidate whose delivery is this arm.
            for c in case["candidates"]:
                if arm["delivery_id"] not in c["delivery_ids"]:
                    continue
                if c["meets"] is True:
                    passing.append(arm["arm_id"])
                verdict = ("passed" if c["meets"] else
                           "missed" if c["meets"] is False else "is pending for")
                pieces.append("%s spent %s for %d outcomes at %s each, and the %s %s the %s "
                              "limit at %s" % (arm["arm_id"], money(c["spend"]), c["orders"],
                                               money(c["cost"]),
                                               request["secondary_metric"].replace("_", " "),
                                               verdict,
                                               percent(float(request["secondary_limit_pct"])),
                                               percent(c["rate"])))
                break
        if not pieces:
            continue
        finding = "; ".join(pieces) + "."
        if passing and len(passing) == len(arms):
            finding += " Both arms clear the limit, so the plan follows the cheaper one."
        elif passing:
            finding += " Only %s clears the limit, so today's plan follows it." % ", ".join(passing)
        else:
            finding += " No arm clears the limit, so nothing from this test is funded today."
        out.append({
            "status": "analyzed",
            "comparison_id": comparison_id,
            "arms": [a["arm_id"] for a in arms],
            "varied": [_last_change(arms)],
            "held_fixed": [h.strip() for h in (arms[0]["held_fixed"] or "").split(",")][:6],
            "finding": finding,
        })

    # A test to run next: only when the client asked for one.
    asked = any(word in request["question"].lower() for word in
                ("test", "compar", "experiment", "variant", "try ", "a/b"))
    pick = funded[0]["candidate"] if funded else None
    if asked and pick is not None:
        element = ("opening scene" if (pick["ad"].get("media_path") or "").endswith(".mp4")
                   else "primary copy")
        entry = {
            "status": "proposed",
            "comparison_id": None,
            "arms": ["current %s" % element, "current %s with the tested edit" % element],
            "varied": [element],
            "held_fixed": ["audience in %s" % pick["place"], "placement", "offer",
                           "budget per arm"],
            "decision_rule": "Switch only if the edit improves cost per outcome and the %s "
                             "stays %s %s after both arms settle." % (
                                 request["secondary_metric"].replace("_", " "),
                                 "at or above" if request["secondary_operator"] == ">="
                                 else "at or below",
                                 percent(float(request["secondary_limit_pct"]))),
        }
        out.append(entry)
    return out


def _last_change(arms):
    """The sentence in the arm notes that says what the test changed."""
    words = ("changed", "added", "adds", "removed", "replaces", "swapped", "cut to")
    for arm in arms:
        sentences = [s.strip() for s in
                     re.split(r"(?<=[.!?])\s+", arm["changed_element"] or "") if s.strip()]
        for sentence in reversed(sentences):
            if any(word in sentence.lower() for word in words):
                return sentence.rstrip(".")
    return "creative treatment"


def column_evidence(case, funded, unfunded, creative, comparisons):
    """Every record we leaned on, with the claim it supports."""
    request = case["request"]
    refs = [{"source_id": request["case_id"],
             "detail": "%s budget, cutoff %s, %s limit at %s" % (
                 money(float(request["budget_usd"])), request["as_of"],
                 request["secondary_metric"].replace("_", " "),
                 percent(float(request["secondary_limit_pct"])))}]

    for scope in case["scopes"]:
        if not scope["eligible"]:
            continue
        cap = scope["max_spend_usd"]
        refs.append({"source_id": scope["scope_id"],
                     "detail": "%s placement, spend cap %s" % (
                         scope.get("region") or scope.get("country"),
                         "none stated" if cap is None else money(cap))})

    for f in funded:
        c = f["candidate"]
        refs.append({"source_id": c["delivery_ids"][0],
                     "detail": "%s spent %s in %s" % (c["ad_id"], money(c["spend"]), c["place"])})
        if c["outcome_reports"]:
            refs.append({"source_id": c["outcome_reports"][0],
                         "detail": "%s produced %d outcomes in %s"
                                   % (c["ad_id"], c["orders"], c["place"])})
        if c["secondary_reports"]:
            refs.append({"source_id": c["secondary_reports"][0],
                         "detail": "%s for %s was %s of %s reviewed" % (
                             request["secondary_metric"].replace("_", " "), c["ad_id"],
                             c["bad"], c["reviewed"])})
        if c["limit_id"]:
            refs.append({"source_id": c["limit_id"],
                         "detail": "signed cap of %s for %s in %s"
                                   % (money(c["ad_cap"]), c["ad_id"], c["place"])})

    # The closest rejections, so the reader can see what was turned down.
    for c in [u for u in unfunded if u["eligible"]][:2]:
        if c["meets"] is False and c["secondary_reports"]:
            refs.append({"source_id": c["secondary_reports"][0],
                         "detail": "%s in %s reached %s against the %s limit"
                                   % (c["ad_id"], c["place"], percent(c["rate"]),
                                      percent(float(request["secondary_limit_pct"])))})
        elif c["secondary_status"] == "pending" and c["secondary_reports"]:
            refs.append({"source_id": c["secondary_reports"][0],
                         "detail": "%s in %s has no reviewed count yet"
                                   % (c["ad_id"], c["place"])})

    for rec in creative:
        if rec.get("source_id"):
            refs.append({"source_id": rec["source_id"],
                         "detail": "creative detail behind the %s recommendation"
                                   % rec["element"]})
    for comparison in comparisons:
        if comparison.get("comparison_id"):
            refs.append({"source_id": comparison["comparison_id"],
                         "detail": "completed comparison behind today's split"})
    return refs


def column_rationale(case, funded, unfunded, budget, left):
    """Three or four sentences that repeat the decision and the reasons."""
    request = case["request"]
    parts = []

    if funded:
        first = funded[0]["candidate"]
        if request["objective"] == "net_value":
            parts.append("Fund %s in %s at %s: %d outcomes are worth %s net on %s of spend."
                         % (first["ad_id"], first["place"], money(funded[0]["amount"]),
                            first["orders"], money(first["net"]), money(first["spend"])))
        elif request["objective"] == "max_confirmed_outcomes":
            parts.append("Fund %s in %s at %s: it has the most confirmed outcomes (%d) among "
                         "the ads that clear the limit."
                         % (first["ad_id"], first["place"], money(funded[0]["amount"]),
                            first["orders"]))
        else:
            parts.append("Fund %s in %s at %s, the best confirmed cost per outcome at %s "
                         "(%d outcomes on %s of spend)."
                         % (first["ad_id"], first["place"], money(funded[0]["amount"]),
                            money(first["cost"]), first["orders"], money(first["spend"])))
        for f in funded[1:]:
            parts.append("Add %s in %s at %s." % (f["candidate"]["ad_id"],
                                                  f["candidate"]["place"],
                                                  money(f["amount"])))
    else:
        parts.append("Nothing is booked today.")
        if not case["candidates"]:
            parts.append("There are no delivery records dated on or before the cutoff.")

    failed = [c for c in unfunded if c["eligible"] and c["meets"] is False]
    failed.sort(key=lambda c: -(c["rate"] or 0))
    for c in failed[:2]:
        if request["secondary_operator"] == ">=":
            parts.append("%s in %s is out: %s, below the %s minimum."
                         % (c["ad_id"], c["place"], percent(c["rate"]),
                            percent(float(request["secondary_limit_pct"]))))
        else:
            parts.append("%s in %s is out: %s against the %s limit."
                         % (c["ad_id"], c["place"], percent(c["rate"]),
                            percent(float(request["secondary_limit_pct"]))))

    pending = [c for c in unfunded if c["eligible"] and c["secondary_status"] == "pending"]
    if pending:
        parts.append("%s in %s has no reviewed count yet, so it cannot be booked today."
                     % (pending[0]["ad_id"], pending[0]["place"]))

    if left and left > 0:
        parts.append("The remaining %s stays unallocated: every eligible placement is at its "
                     "cap or has no settled result." % money(left))
    elif budget == 0:
        parts.append("The budget is already committed, so this is a creative call only.")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# SECTION 7 - Put one request together, then run them all
# ---------------------------------------------------------------------------

def plan_one(request):
    """Run the whole job for one request and return the eight values."""
    case = load_case(request)
    candidates = build_candidates(case)
    case["candidates"] = candidates                 # comparisons need this list
    funded, left = allocate(case, candidates)

    funded_keys = {(f["candidate"]["ad_id"], f["candidate"]["scope_id"]) for f in funded}
    unfunded = [c for c in candidates
                if (c["ad_id"], c["scope_id"]) not in funded_keys]

    creative = column_creative(case, funded, candidates)
    comparisons = column_comparisons(case, funded)
    metrics = column_metrics(request, candidates, funded)
    evidence = column_evidence(case, funded, unfunded, creative, comparisons)
    why = column_rationale(case, funded, unfunded, float(request["budget_usd"]), left)

    # json.dumps with no spaces keeps each cell on one line, as the contract asks.
    dump = lambda value: json.dumps(value, separators=(",", ":"))  # noqa: E731
    return {
        "case_id": request["case_id"],
        "allocations_json": dump(column_allocations(funded)),
        "unallocated_budget_usd": left,
        "decision_metrics_json": dump(metrics),
        "creative_recommendations_json": dump(creative),
        "comparisons_json": dump(comparisons),
        "evidence_refs_json": dump(evidence),
        "rationale": why,
    }


def main():
    # A friendly stop if the file is not sitting next to the dataset.
    if not os.path.isdir(DATASET):
        print("I cannot find the dataset folder here.")
        print("Run this file from the contest repository root, where dataset/ lives.")
        return

    # Optional first argument: a different request file. Without one we use
    # the scored file from the settings in section 1.
    requests_path = sys.argv[1] if len(sys.argv) > 1 else REQUESTS
    with open(requests_path, newline="", encoding="utf-8") as handle:
        requests = list(csv.DictReader(handle))
    os.makedirs(TRACES, exist_ok=True)
    print("Read %d requests." % len(requests))

    rows = []
    for number, request in enumerate(requests, start=1):
        row = plan_one(request)
        rows.append(row)

        # Save one small trace per case: what was retrieved, what was funded, why.
        case = load_case(request)
        trace = {
            "case_id": request["case_id"],
            "as_of": request["as_of"],
            "budget_usd": request["budget_usd"],
            "objective": request["objective"],
            "retrieved": {
                "scopes": [{"scope_id": s["scope_id"],
                            "eligible": s["eligible"],
                            "cap": s["max_spend_usd"]} for s in case["scopes"]],
                "deliveries_before_cutoff": len(case["deliveries"]),
                "outcome_reports_seen": len(case["outcomes"]),
                "secondary_reports_seen": len(case["secondary"]),
                "ad_limits_seen": len(case["limits"]),
                "tests_seen": len(case["tests"]),
                "video_segments_seen": len(case["segments"]),
            },
            "allocations": json.loads(row["allocations_json"]),
            "unallocated_budget_usd": row["unallocated_budget_usd"],
            "decision_metrics": json.loads(row["decision_metrics_json"]),
            "evidence_refs": json.loads(row["evidence_refs_json"]),
            "rationale": row["rationale"],
        }
        with open(os.path.join(TRACES, request["case_id"] + ".json"), "w",
                  encoding="utf-8") as handle:
            json.dump(trace, handle, indent=1)
        if number % 50 == 0:
            print("  %d of %d done..." % (number, len(requests)))

    with open(OUTPUT, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)

    funded = sum(1 for row in rows if row["allocations_json"] != "[]")
    print("Wrote %d plans to %s. %d have a funded booking." % (len(rows), OUTPUT, funded))


if __name__ == "__main__":
    main()

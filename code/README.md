# Are the Campaigns Working: my solution

This is my December 2026 Orchestrate submission. It is one Python program that
reads the 500 marketing requests, decides where each client's budget should go,
and writes `output.csv`. A second program grades the result.

## What is in here

```text
code/
├── main.py                  the agent: reads the requests, writes output.csv
├── README.md                this file
├── evaluation/
│   ├── main.py              the evaluator
│   ├── evaluation.md        one verdict per case, written by the evaluator
│   └── usage_report.md      model calls, tokens and cost
└── traces/                  one small JSON per case: what it retrieved and why
```

## Setup

Python 3 only. Nothing to install. The program uses only the standard library
(`csv`, `json`, `os`, `re`, `sqlite3`, `sys`), so there is no requirements file
and no lockfile. There are no API keys and it never touches the network.

It needs the contest dataset in the folder it runs from, which is how the
repository ships it:

```text
<repo>/
├── dataset/          the supplied files, unchanged
├── output.csv        written by main.py
└── code/             this folder
```

## Run it

From the repository root:

```bash
python code/main.py
```

That reads `dataset/marketing_requests.csv` and writes `output.csv` with the
eight required columns, one row per scored request. It prints a progress line
every 50 requests and ends with a count.

Then grade it:

```bash
python code/evaluation/main.py
```

That writes `code/evaluation/evaluation.md`.

To try it on the 37 worked samples instead of the 500 scored requests:

```bash
python code/main.py dataset/sample_marketing_requests.csv
python code/evaluation/main.py output.csv dataset/sample_marketing_requests.csv
```

If you do that, delete `code/traces/` afterwards and run the full command again
before zipping. The sample run adds 37 trace files next to the 500 scored ones,
and the zip should only carry the scored ones.

## How the agent decides

For each request it does four things.

1. **Loads only what existed by the cutoff.** Every query filters on the
   request's `as_of` date. A report dated after it is ignored, even if it is
   sitting in the table.
2. **Works out two numbers per ad per placement.** Cost per qualifying outcome
   (spend divided by outcomes), and the secondary rate (bad count divided by
   reviewed count). A report with no count yet but a `settles_on` date is
   marked `pending`, never zero.
3. **Drops what is not allowed.** Placements that are not eligible, ads with no
   outcomes, ads whose secondary result is not settled, and ads that miss the
   client's limit.
4. **Fills the money.** It sorts what is left by the client's objective and
   gives each ad the smallest of: budget left, the placement's cap, and any
   signed cap on that ad. Whole dollars only. Anything that cannot be spent
   inside those limits is reported as `unallocated_budget_usd`.

It sorts by the request's `objective` field: cheapest cost per outcome, most
outcomes, or most net value per dollar.

## How it uses comparison results

If `ab_tests` has a finished comparison for the same deliveries, reported by the
cutoff, the plan reports it as `analyzed`: the two arms, what changed between
them, what was held fixed, and a finding built from each arm's own spend,
outcomes and secondary rate. Only one element changes in those tests, so the
finding can credit that element. The funded ad follows the arm that clears the
limit.

When the request asks for a test, the plan also adds a `proposed` entry: the
arms, the single element that changes, what stays fixed, and the rule for
switching once results settle.

The proposed entry appears when the question contains one of these words: test,
compare or comparison, experiment, variant, try, a/b. It does not include a cost
estimate or a deadline check, because my code does not read a per-arm price out
of the question.

## How the evaluator reviews decisions

`code/evaluation/main.py` reads my `output.csv` and the dataset and checks every
case on four things:

- **Format.** The eight columns exist, every `_json` cell parses into a list of
  objects, and the rationale is not empty.
- **Evidence.** Every cited source ID exists in the dataset, and no cited record
  is dated after that case's `as_of`.
- **Reasoning.** Spend, qualifying outcomes, cost per outcome and the secondary
  rate are recomputed from the delivery, outcome and secondary tables and
  compared with what the plan says. Creative and comparison entries must point
  at real ads, real video segments and real comparisons.
- **Decision.** Allocations plus unallocated equal the budget; every funded
  placement is eligible and inside its market cap and any signed ad cap; every
  funded ad has a settled secondary result inside the limit.

It writes one verdict line per case, with the reason in whichever column failed.

## Model calls, tokens and cost

The program makes no model calls while it runs. It is arithmetic and string
building, so runtime tokens and runtime cost are zero. That is what
`evaluation/usage_report.md` says.

I wrote the code with an AI chat assistant helping me. Token counts for that
conversation were not tracked, so the usage report does not state any. It says
plainly that the assistant was used for development and that the finished
program does not call a model.

## Determinism

There is no randomness, no clock reading and no network call, so two runs on the
same inputs produce the same `output.csv`. Where two ads tie exactly on the
objective, the order is broken by placement ID and then ad ID so the result does
not wobble between runs.

## Known limits

- It does not look at the creative images or video frames. When it recommends a
  video edit it cites a measured timestamp window from the segment data, and
  otherwise it cites a line of copy. It never describes a picture it did not see.
- A few requests add extra rules in prose, such as requiring a minimum number of
  confirmed outcomes before funding an unproven ad. My code applies the rules
  that live in the data (eligibility, caps, limits, objective); those extra
  prose rules are not coded.
- The decision metrics list the funded ads plus the closest rejected ones, up to
  eight rows per case, to keep each cell readable.

# Are the Campaigns Working?

My December 2026 HackerRank Orchestrate submission. The question was whether 30 client campaigns are working, given a year of delivery and outcome data. One Python 3 program reads 500 marketing requests, decides where each budget goes, and writes `output.csv`. No model calls, no API keys, no network: arithmetic over the supplied data, so every number traces back to a record. It will not use a report dated after the request's `as_of` cutoff, will not treat a pending result as zero, and will not fund an ad it cannot settle. A second program recomputes every figure and fails any case where the two disagree.

## The numbers

- 500 requests across 30 client campaigns
- 498 funded; money that cannot be spent inside the caps is reported as unallocated budget
- 0.4 seconds for the full run
- 0 model calls, 0 tokens, $0.00 at runtime
- 8 output columns

## Run it

Python 3, standard library, nothing to install.

The contest dataset is not included in this repo. Put the supplied `dataset/` folder at the root first.

```bash
python3 code/main.py                # writes output.csv
python3 code/evaluation/main.py     # writes code/evaluation/evaluation.md
```

`code/README.md` has the dataset layout, sample commands and traces.

## How the decision works

Four steps per request. Load only what existed by the cutoff. Compute cost per qualifying outcome and the secondary rate for each ad in each placement. Drop ineligible placements, ads with no outcomes, ads whose secondary result is unsettled, and ads over the client's limit. Sort what is left by the request's objective and fill the money greedily, giving each ad the smallest of remaining budget, placement cap and any signed ad cap, in whole dollars.

## How the evaluator checks it

It recomputes instead of trusting. Format: eight columns, parseable `_json` cells, non-empty rationale. Evidence: every cited ID exists and predates the cutoff. Reasoning: spend, outcomes, cost per outcome and the secondary rate rebuilt from the source tables and compared. Decision: allocations plus unallocated equal the budget; every funded ad is eligible, inside its caps and settled inside the limit.

## Known limits

- It does not read creative images or video frames. A suggested video edit cites a measured timestamp window, not a picture it did not see.
- A few requests add prose rules, such as a minimum number of confirmed outcomes before funding an unproven ad. Those are not coded.
- Each case lists funded ads plus the closest rejected, up to eight rows.

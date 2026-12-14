# Desire Path feedback

1. Which tool requests recur across hosts, how many sessions and occurrences
   support each proposal, and when was it last seen?
2. Can we filter by category or minimum sessions while keeping distinct
   rejection reasons separate?

The `desire_proposals` query answers these from the latest snapshot per host.
The two-host example in `tests/test_desire_path.py` expects six proposals.

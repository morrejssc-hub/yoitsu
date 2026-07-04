# M3 Feedback Probe — Summary

## Per-seed results

| seed | round | arm | solved | answers | failure_class | jobs | depth | shared_wb | chain_recall | wallet_$ | dur_s |
|------|-------|-----|--------|---------|---------------|------|-------|-----------|-------------|----------|-------|
| 13 | 1 | control | False | False | decompose_but_fail:spawn_rejected | 50 | 4 | False | 0.000 | $0.0899 | 407 |
| 17 | 1 | control | False | False | decompose_but_fail:spawn_rejected | 36 | 3 | False | 0.000 | $0.0879 | 433 |
| 23 | 1 | control | False | False | decompose_but_fail:budget | 57 | 4 | True | 0.000 | $0.0857 | 428 |
| 13 | 2 | treatment | False | False | decompose_but_fail:budget | 74 | 6 | True | 0.000 | $0.1749 | 656 |
| 17 | 2 | treatment | False | False | decompose_but_fail:budget | 33 | 5 | True | 0.000 | $0.0834 | 351 |
| 23 | 2 | treatment | False | False | decompose_but_fail:budget | 23 | 3 | True | 0.000 | $0.0675 | 317 |
| 23 | 1 | control | True | True | solved | 134 | 7 | True | 1.000 | $0.3113 | 913 |
| 17 | 1 | control | False | False | decompose_but_fail:budget | 83 | 9 | True | 0.000 | $0.2410 | 782 |
| 13 | 2 | treatment | False | False | decompose_but_fail:budget | 197 | 9 | True | 0.000 | $0.3638 | 1309 |
| 23 | 2 | treatment | True | True | solved | 33 | 3 | True | 1.000 | $0.0991 | 369 |

## Cost totals
  rounds: 10
  wallet_cost: $1.6044
  nominal_cost: $4.8101
  total_tokens: 36,014,709
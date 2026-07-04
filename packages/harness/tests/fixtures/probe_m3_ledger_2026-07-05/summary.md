# M3 Feedback Probe — Summary

## Per-seed results

| seed | round | arm | solved | answers | failure_class | jobs | depth | shared_wb | chain_recall | wallet_$ | dur_s |
|------|-------|-----|--------|---------|---------------|------|-------|-----------|-------------|----------|-------|
| 13 | 1 | control | False | False | decompose_but_fail:spawn_rejected | 78 | 4 | False | 0.000 | $0.1486 | 477 |
| 17 | 1 | control | True | True | solved | 40 | 4 | True | 1.000 | $0.1101 | 536 |
| 23 | 1 | control | False | False | decompose_but_fail:budget | 72 | 4 | True | 0.000 | $0.1516 | 597 |
| 13 | 2 | treatment | False | False | decompose_but_fail:budget | 56 | 3 | True | 0.000 | $0.1324 | 562 |
| 17 | 2 | treatment | True | True | solved | 35 | 4 | True | 1.000 | $0.0825 | 384 |
| 23 | 2 | treatment | False | False | decompose_but_fail:budget | 74 | 4 | True | 0.000 | $0.1479 | 611 |

## Cost totals
  rounds: 6
  wallet_cost: $0.7731
  nominal_cost: $2.1008
  total_tokens: 14,163,209
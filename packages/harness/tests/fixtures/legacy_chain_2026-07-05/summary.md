# Legacy Chain — Summary

## chain 11 (rotate)

| metric | r1 | r2 | r3 | r4 | r5 |
|--------|----|----|----|----|----|
| seed | 11 | 111 | 211 | 311 | 411 |
| solved | False | False | False | False | True |
| failure | decompose_but_fail:budget | decompose_but_fail:budget | decompose_but_fail:spawn_rejected | decompose_but_fail:budget | solved |
| jobs | 51 | 29 | 29 | 43 | 8 |
| spawn_rejected | 11 | 1 | 1 | 13 | 0 |
| read_back | True | True | False | True | True |
| legacy_in | 0 | 4096 | 4095 | 107 | 3092 |
| legacy_out | 4096 | 4095 | 107 | 3092 | 3583 |
| nominal_$ | 0.370 | 0.380 | 0.378 | 0.379 | 0.128 |

## chain 13 (rotate)

| metric | r1 | r2 | r3 | r4 | r5 |
|--------|----|----|----|----|----|
| seed | 13 | 113 | 213 | 313 | 413 |
| solved | False | False | False | True | True |
| failure | decompose_but_fail:budget | decompose_but_fail:budget | decompose_but_fail:budget | solved | solved |
| jobs | 82 | 41 | 61 | 26 | 1 |
| spawn_rejected | 16 | 5 | 16 | 1 | 0 |
| read_back | True | True | True | True | False |
| legacy_in | 0 | 3724 | 0 | 2234 | 2686 |
| legacy_out | 3724 | 0 | 2234 | 2686 | 2127 |
| nominal_$ | 0.352 | 0.371 | 0.365 | 0.206 | 0.255 |

## chain 14 (rotate)

| metric | r1 | r2 | r3 | r4 | r5 |
|--------|----|----|----|----|----|
| seed | 14 | 114 | 214 | 314 | 414 |
| solved | False | False | False | False | False |
| failure | decompose_but_fail:budget | decompose_but_fail:budget | decompose_but_fail:budget | decompose_but_fail:budget | decompose_but_fail:budget |
| jobs | 72 | 53 | 64 | 91 | 62 |
| spawn_rejected | 10 | 11 | 17 | 29 | 8 |
| read_back | True | True | True | True | True |
| legacy_in | 0 | 0 | 0 | 121 | 2509 |
| legacy_out | 0 | 0 | 121 | 2509 | 3470 |
| nominal_$ | 0.367 | 0.366 | 0.363 | 0.351 | 0.356 |

## chain 15 (rotate)

| metric | r1 | r2 | r3 | r4 | r5 |
|--------|----|----|----|----|----|
| seed | 15 | 115 | 215 | 315 | 415 |
| solved | True | False | True | True | True |
| failure | solved | decompose_but_fail:budget | solved | solved | solved |
| jobs | 31 | 25 | 56 | 14 | 19 |
| spawn_rejected | 4 | 2 | 5 | 0 | 0 |
| read_back | True | True | True | True | True |
| legacy_in | 0 | 3527 | 4096 | 4096 | 4042 |
| legacy_out | 3527 | 4096 | 4096 | 4042 | 4096 |
| nominal_$ | 0.314 | 0.385 | 0.325 | 0.156 | 0.136 |

## chain 17 (rotate)

| metric | r1 | r2 | r3 | r4 | r5 |
|--------|----|----|----|----|----|
| seed | 17 | 117 | 217 | 317 | 417 |
| solved | False | True | False | True | False |
| failure | non_decompose | solved | decompose_but_fail:budget | solved | decompose_but_fail:budget |
| jobs | 1 | 19 | 20 | 8 | 31 |
| spawn_rejected | 0 | 0 | 1 | 0 | 2 |
| read_back | False | True | True | True | True |
| legacy_in | 0 | 3455 | 4096 | 3564 | 3789 |
| legacy_out | 3455 | 4096 | 3564 | 3789 | 3819 |
| nominal_$ | 0.372 | 0.180 | 0.184 | 0.141 | 0.267 |

## chain 19 (rotate)

| metric | r1 | r2 | r3 | r4 | r5 |
|--------|----|----|----|----|----|
| seed | 19 | 119 | 219 | 319 | 419 |
| solved | False | False | False | True | True |
| failure | decompose_but_fail:spawn_rejected | decompose_but_fail:budget | non_decompose | solved | solved |
| jobs | 50 | 67 | 1 | 33 | 5 |
| spawn_rejected | 14 | 12 | 0 | 1 | 0 |
| read_back | False | True | False | False | False |
| legacy_in | 0 | 0 | 2442 | 2806 | 2931 |
| legacy_out | 0 | 2442 | 2806 | 2931 | 2923 |
| nominal_$ | 0.372 | 0.354 | 0.377 | 0.373 | 0.119 |

## Cost totals
  rounds: 30
  nominal: $9.043
  wallet:  $1.847
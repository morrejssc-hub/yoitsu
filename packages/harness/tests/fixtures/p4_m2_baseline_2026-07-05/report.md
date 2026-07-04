# P4 Sweep Report

## Arm summary
### convention_intent_rate
  cf=0  mean=0.500  n=2  95%CI=[0.000,1.000]
  cf=2  mean=1.000  n=2  95%CI=[1.000,1.000]
  diff (cf2-cf0) = +0.500

### shared_read_back_rate
  cf=0  mean=0.500  n=2  95%CI=[0.000,1.000]
  cf=2  mean=1.000  n=2  95%CI=[1.000,1.000]
  diff (cf2-cf0) = +0.500

### cross_writer_hit_rate
  cf=0  mean=0.375  n=2  95%CI=[0.000,0.750]
  cf=2  mean=0.975  n=2  95%CI=[0.950,1.000]
  diff (cf2-cf0) = +0.600

### solve_rate
  cf=0  mean=0.500  n=2  95%CI=[0.000,1.000]
  cf=2  mean=0.500  n=2  95%CI=[0.000,1.000]
  diff (cf2-cf0) = +0.000

## Cost totals
  rounds recorded : 4
  nominal cost    : $1.174
  wallet cost     : $0.433
  total tokens    : 7,916,094

## Economy health
  ledger conserved : 4/4
  gauge audit ok   : 4/4
  (spent+fees)/B   : mean=0.821  max=1.006  (post predictive-gate expectation ≈ ≤1.02)

## cf=0 arm (2 rounds)
  n_jobs                   : mean=40.00  95%CI=[23.00,57.00]
  tree_depth               : mean=3.50  95%CI=[3.00,4.00]
  spawn_rejected           : mean=7.50  95%CI=[1.00,14.00]
  gate_hits                : mean=7.50  95%CI=[1.00,14.00]
  endgame_count            : mean=0.00  95%CI=[0.00,0.00]
  duration_s               : mean=445.10  95%CI=[291.30,598.90]
  nominal_cost             : $0.546
  wallet_cost              : $0.186

## cf=2 arm (2 rounds)
  n_jobs                   : mean=59.00  95%CI=[36.00,82.00]
  tree_depth               : mean=4.00  95%CI=[4.00,4.00]
  spawn_rejected           : mean=9.50  95%CI=[5.00,14.00]
  gate_hits                : mean=9.50  95%CI=[5.00,14.00]
  endgame_count            : mean=0.00  95%CI=[0.00,0.00]
  duration_s               : mean=543.30  95%CI=[501.00,585.60]
  nominal_cost             : $0.628
  wallet_cost              : $0.247

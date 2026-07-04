# P4 Sweep Report

## Arm summary
### convention_intent_rate
  cf=0  mean=0.950  n=20  95%CI=[0.850,1.000]
  cf=2  mean=1.000  n=20  95%CI=[1.000,1.000]
  diff (cf2-cf0) = +0.050

### shared_read_back_rate
  cf=0  mean=0.650  n=20  95%CI=[0.450,0.850]
  cf=2  mean=0.850  n=20  95%CI=[0.700,1.000]
  diff (cf2-cf0) = +0.200

### cross_writer_hit_rate
  cf=0  mean=0.630  n=20  95%CI=[0.427,0.828]
  cf=2  mean=0.838  n=20  95%CI=[0.682,0.983]
  diff (cf2-cf0) = +0.208

### solve_rate
  cf=0  mean=0.100  n=20  95%CI=[0.000,0.250]
  cf=2  mean=0.100  n=20  95%CI=[0.000,0.250]
  diff (cf2-cf0) = +0.000

## Cost totals
  rounds recorded : 40
  nominal cost    : $13.870
  wallet cost     : $5.132
  total tokens    : 93,624,910

## Economy health
  ledger conserved : 40/40
  gauge audit ok   : 40/40
  (spent+fees)/B   : mean=0.960  max=1.016  (post predictive-gate expectation ≈ ≤1.02)

## cf=0 arm (20 rounds)
  n_jobs                   : mean=56.45  95%CI=[50.20,62.55]
  tree_depth               : mean=4.05  95%CI=[3.70,4.35]
  spawn_rejected           : mean=11.45  95%CI=[8.65,14.40]
  gate_hits                : mean=11.45  95%CI=[8.65,14.40]
  endgame_count            : mean=0.00  95%CI=[0.00,0.00]
  duration_s               : mean=550.69  95%CI=[503.69,597.67]
  nominal_cost             : $6.878
  wallet_cost              : $2.564

## cf=2 arm (20 rounds)
  n_jobs                   : mean=56.60  95%CI=[50.15,62.85]
  tree_depth               : mean=4.10  95%CI=[3.80,4.40]
  spawn_rejected           : mean=12.35  95%CI=[9.65,15.10]
  gate_hits                : mean=12.35  95%CI=[9.65,15.10]
  endgame_count            : mean=0.00  95%CI=[0.00,0.00]
  duration_s               : mean=548.20  95%CI=[512.73,578.77]
  nominal_cost             : $6.992
  wallet_cost              : $2.568

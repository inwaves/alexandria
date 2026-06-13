# Code

- `experiment.py` — one full run for one seed: pretrain the base model on the
  skewed addition mix, apply GRPO-style RLVR with exact-match reward, then
  measure exact per-problem answer probabilities and greedy accuracy for both
  the base and the RLVR checkpoints. Writes `../results/metrics_seed<seed>.json`.
- `make_summary.py` — aggregates all seeds: analytic pass@k curves, support
  sizes at thresholds, expansion/lost-support counts, crossover points, and
  the two figures. Writes `../results/summary.json` and PNGs.

Reproduce:

```bash
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install matplotlib
python3 experiment.py --seed 17
python3 experiment.py --seed 23
python3 make_summary.py
```

Configuration is embedded in each `metrics_seed*.json` under `config`.
Model checkpoints are not retained; runs are deterministic per seed on CPU
(threads pinned to 2).

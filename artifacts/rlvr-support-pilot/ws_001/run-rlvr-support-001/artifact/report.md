# RLVR Support: Sharpening or Expansion?

Run: `run-rlvr-support-001` · Workstream: `ws_001` · Contract: `contract_rlvr_support` v1
Source: `maestro/run-rlvr-support-001` · Date: 2026-06-12

## Summary

In a controlled testbed where support is exactly measurable, RLVR sharpened
and contracted the base policy's existing support and never expanded it.
Across four RL strengths and two seeds (eight runs), no RLVR checkpoint ever
solved a problem the base policy did not already assign at least 2.0e-3
probability; the never-pretrained problem family was never solved at any k up
to 4096; tail support contracted monotonically with optimization strength; and
RL trained exclusively on low-support problems collapsed the policy instead of
expanding it.

## Research Question

Does RLVR merely concentrate probability mass on solutions the base policy
could already produce (sharpening its support), or can it make the model solve
problems outside the base policy's practical support (expansion)? See the
contract for why this matters: if RLVR only sharpens, base-model pass@k
upper-bounds what an RLVR'd descendant can be elicited to do.

## Method

**Why a controlled testbed.** No public base + RLVR'd model pair of the same
lineage is hosted for inference, and the available compute is 2 CPU cores, so
frontier-model pass@k comparisons were not honestly runnable. Instead the
design makes support *exactly* measurable: integer addition has a single
correct answer string, so P(correct | prompt) is computed exactly by teacher
forcing, and pass@k at temperature 1.0 follows analytically as 1-(1-p)^k.
Nothing is estimated by sampling.

**Testbed.** A char-level decoder-only transformer (4 layers, d=128, 4 heads,
ctx 24, 800,014 parameters) is pretrained on `a+b=` → `sum\n` with a skewed
family mix:

| family | operands | share of pretraining |
|---|---|---|
| f1_two_digit | both in [0, 99] | 99.5% |
| f2_three_digit | at least one in [100, 999] | 0.5% |
| f3_four_digit | at least one in [1000, 9999] | 0% (never seen) |

Pretraining: 4000 steps, batch 256, AdamW lr 3e-4, loss on answer tokens.
Evaluation: 200 fixed problems per family (eval seed 1234), excluded from both
pretraining and RL prompt sampling. Two seeds (17, 23); identical seeds
reproduce bit-identical base models, so all RL configurations for a seed start
from the same base checkpoint.

**RLVR recipe.** GRPO-style: 24 prompts/step, group size 8 at temperature 1.0,
exact-match reward, advantage = reward minus group mean, AdamW, gradient
clipping 1.0, no KL term (R1-Zero style). Configurations:

| config | rl_lr | steps | RL prompt families |
|---|---|---|---|
| weak (ablation) | 3e-5 | 600 | uniform over all three |
| **standard (main)** | 8e-5 | 1200 | uniform over all three |
| strong (ablation) | 2e-4 | 1200 | uniform over all three |
| concentrated prolonged (ablation) | 8e-5 | 2400 | f2 + f3 only |

The concentrated prolonged configuration is deliberately the most favorable
condition for expansion: the entire sampling budget on the low-support
families, for twice as many steps.

## Results

### Base support structure

| family | greedy acc (s17 / s23) | median P(correct) | pass@1024 (s17 / s23) | support P>1e-6 (of 200) |
|---|---|---|---|---|
| f1_two_digit | 0.985 / 1.000 | ≈ 0.999 | 1.000 / 1.000 | 200 / 200 |
| f2_three_digit | 0.010 / 0.015 | ≈ 2.2e-3 | 0.764 / 0.899 | 198 / 198 |
| f3_four_digit | 0.000 / 0.000 | ≈ 4e-12 | 0.000 / 0.000 | 0 / 1 |

f2 is the informative family: rarely sampled correct at k=1, but most of it is
inside practical support — base pass@1024 reaches 0.76-0.90.

### Main runs (standard recipe, uniform mix, lr 8e-5, 1200 steps)

Sharpening exists but is modest and partly seed-dependent. On f2, analytic
pass@1 roughly doubled: 0.0039 → 0.0080 (seed 17) and 0.0156 → 0.0345
(seed 23); greedy accuracy moved only on seed 23 (1.5% → 4.5%).

Every gain stayed inside measured base support. Across both seeds, the
problems newly solved greedily by RLVR had base probability ≥ 2.0e-3 (minimum;
median ≈ 1e-2), and zero RL-solved problems sat below the 1e-6
practical-support threshold (`rl_solved.n_below_support_eps = 0` in
`results/summary.json`).

The base model overtakes RLVR at moderate k: base pass@k ≥ RLVR pass@k from
k=32 (seed 17) and k=8 (seed 23) onward. At k=1024 on f2, RLVR is well below
base: 0.764 → 0.472 (s17) and 0.899 → 0.364 (s23) — see
`results/pass_at_k.png`.

Support contracted: f2 problems with P>1e-6 fell from 198 → 186 (s17) and
198 → 160 (s23); on seed 23, 17 problems fell from P_base > 1e-2 to
P_RLVR < 1e-6 (`results/support_scatter.png` shows the f2 cloud displaced
below the diagonal).

f3 never produced a single solve, and its (already negligible) correct-answer
probabilities declined under RL.

### RL-strength sweep

f2 columns are (seed 17 / seed 23); f1 greedy shows collateral damage.

| config | f1 greedy | f2 greedy | f2 pass@1024 | f2 support P>1e-6 |
|---|---|---|---|---|
| base | 0.985 / 1.000 | 0.010 / 0.015 | 0.764 / 0.899 | 198 / 198 |
| weak 3e-5 | 0.985 / 1.000 | 0.005 / 0.050 | 0.707 / 0.698 | 195 / 197 |
| standard 8e-5 | 0.965 / 0.985 | 0.010 / 0.045 | 0.472 / 0.364 | 186 / 160 |
| strong 2e-4 | 0.790 / 0.840 | 0.010 / 0.015 | 0.301 / 0.247 | 171 / 117 |
| concentrated prolonged | 0.155 / 0.355 | 0.000 / 0.010 | 0.074 / 0.166 | 78 / 104 |

Two monotone trends: tail support and large-k coverage of the rare family
shrink with RL strength, and beyond the productive window the well-trained
family is damaged too.

The concentrated prolonged configuration — the most favorable condition for
expansion — is the most destructive: on seed 17 the training reward collapsed
to ≈ 0 and stayed there, f1 greedy fell from 0.985 to 0.155, and f2 lost even
its base-level greedy solves. Mechanistically (interpretation, medium
confidence): with prompts drawn only from families the policy can barely
solve, almost every GRPO group has uniform zero reward and contributes no
gradient; the rare hits spike the optimizer, Adam momentum keeps applying
updates afterwards, and with no KL anchor the policy drifts destructively —
squeezing out the support it had rather than amplifying it.

### Expansion check

Across all eight runs and all three families: the number of RL-greedy-solved
problems with P_base < 1e-6 is **zero**. f3 was never solved at any k ≤ 4096
by any checkpoint. No configuration produced an RLVR pass@k above base pass@k
at large k on any family.

## Answer to the contract question

At this scale, with a standard no-KL RLVR recipe: **RLVR focuses the support;
it does not expand it.** Where it worked, it concentrated probability on
solutions already inside the base policy's measured support (sharpening);
everywhere else it removed probability mass (squeezing), increasingly so with
optimization strength; and pushed hardest toward unsupported problems, it
destroyed the policy rather than extending it. This is consistent with the
pass@k upper-bound thesis of arXiv:2504.13837. Our prolonged, concentrated
condition did not reproduce the boundary expansion reported by
arXiv:2505.24864 — but see limitations: ProRL's recipe includes KL control and
reference-policy resets that this testbed deliberately omitted.

## Claims

1. **(high confidence)** RLVR gains stayed strictly within measured base
   support: every problem any RLVR checkpoint solved greedily had
   P_base ≥ 2.0e-3, and none had P_base < 1e-6, across all four
   configurations and both seeds. *Caveat: greedy solving is a strict
   criterion; sub-greedy probability increases are covered by the pass@k
   curves.*
2. **(high confidence)** No expansion of practical support occurred: the
   never-pretrained family was never solved at any k ≤ 4096, and base pass@k
   overtook RLVR pass@k by k=8-32 on the rare family. *Caveat: 200 evaluation
   problems per family; expansion rarer than ~0.5% per family would be
   missed.*
3. **(high confidence)** RLVR contracted tail support monotonically with
   optimization strength: rare-family support (P>1e-6) fell from 198/200 to
   78-104/200 across the sweep, with pass@1024 declining correspondingly.
   *Caveat: contraction magnitude is recipe-specific (no KL anchor).*
4. **(medium confidence)** Sharpening was modest and seed-dependent, and
   forcing amplification of low-support problems via concentration and
   prolongation collapsed the policy instead of expanding support. *Caveats:
   two seeds; the collapse mechanism (sparse-hit optimizer dynamics without a
   KL anchor) is an interpretation, and KL-anchored recipes may behave
   differently.*

## Attention-boundary checks (from the contract)

- **Reward gaming:** the verifier is exact string match on the full answer;
  no gameable channel was observed. The degenerate behaviour observed was
  support collapse, flagged above.
- **Contaminated evaluation:** evaluation problems were excluded from both
  pretraining and RL prompt sampling by construction.
- **Scale limits:** this experiment cannot bound frontier-model behaviour; it
  is flagged as the primary limitation rather than buried.

## Limitations

1. Toy scale: a 0.8M-parameter char-level transformer on integer addition;
   conclusions may not transfer to frontier models or natural-language
   reasoning tasks.
2. R1-Zero-style recipe without a KL anchor; KL-regularized or reset-based
   recipes (as in ProRL) may behave differently, so the collapse under
   prolonged concentrated RL does not refute expansion claims for those
   recipes.
3. Two seeds per configuration; sharpening magnitude was seed-dependent.
4. pass@k is analytic from exact per-problem probabilities at temperature
   1.0; greedy accuracy is reported separately and can differ from pass@1.
5. Model checkpoints were not retained in the bundle; runs are reproducible
   from seeds and embedded configs.

## Reproduction

```bash
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install matplotlib
cd artifact/code
python3 experiment.py --seed 17 --rl-lr 8e-5 --rl-steps 1200   # main, ~50 min on 2 CPU cores
python3 experiment.py --seed 23 --rl-lr 8e-5 --rl-steps 1200
python3 make_summary.py
# ablations:
#   --rl-lr 3e-5 --rl-steps 600
#   --rl-lr 2e-4 --rl-steps 1200
#   --rl-lr 8e-5 --rl-steps 2400 --rl-families f2_three_digit,f3_four_digit
```

Each `results/*.json` embeds its full configuration under `config`.

## Files

- `code/` — experiment and aggregation scripts.
- `results/metrics_seed{17,23}.json` — main runs: per-problem exact
  log-probabilities (base and RLVR) and greedy outcomes for 600 problems.
- `results/ablation_rllr3e-5_*`, `results/ablation_rllr2e-4_*`,
  `results/ablation_f2f3_prolonged_*` — the sweep runs (same schema).
- `results/summary.json` — aggregated analysis of the main runs.
- `results/pass_at_k.png`, `results/support_scatter.png` — figures.
- `logs/` — per-step training logs for every run.

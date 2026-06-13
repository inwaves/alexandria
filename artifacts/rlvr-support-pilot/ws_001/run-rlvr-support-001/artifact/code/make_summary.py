#!/usr/bin/env python3
"""Aggregate RLVR support metrics across seeds: pass@k, support analysis, plots.

Reads metrics_seed*.json from --results (default ../results), writes
summary.json plus pass_at_k.png and support_scatter.png next to them.

pass@k is analytic: every problem has one correct answer, so for measured
p = P(correct | prompt) at temperature 1.0, pass@k = 1 - (1 - p)^k exactly.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

FAMILIES = ("f1_two_digit", "f2_three_digit", "f3_four_digit")
KS = [1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024, 2048, 4096]
SUPPORT_EPS = 1e-6  # "practical support": pass@1e6 would still be ~0 below this
FLOOR = 1e-12


def pass_at_k(probs: list[float], k: int) -> float:
    return sum(1.0 - (1.0 - min(max(p, 0.0), 1.0)) ** k for p in probs) / len(probs)


def family_records(metrics: dict, family: str) -> list[dict]:
    return [r for r in metrics["eval"]["problems"] if r["family"] == family]


def analyze_seed(metrics: dict) -> dict:
    out: dict = {"seed": metrics["seed"], "families": {}}
    for family in FAMILIES:
        records = family_records(metrics, family)
        p_base = [math.exp(r["logp_base"]) for r in records]
        p_rl = [math.exp(r["logp_rl"]) for r in records]
        rl_solved = [r for r in records if r["rl_greedy"] == 1]
        rl_solved_p_base = sorted(math.exp(r["logp_base"]) for r in rl_solved)
        expansion = [
            {"a": r["a"], "b": r["b"], "p_base": math.exp(r["logp_base"])}
            for r in rl_solved
            if math.exp(r["logp_base"]) < SUPPORT_EPS
        ]
        lost = sum(
            1
            for r in records
            if math.exp(r["logp_base"]) > 1e-2 and math.exp(r["logp_rl"]) < SUPPORT_EPS
        )
        base_curve = {k: round(pass_at_k(p_base, k), 4) for k in KS}
        rl_curve = {k: round(pass_at_k(p_rl, k), 4) for k in KS}
        crossover = next(
            (k for k in KS if k > 1 and base_curve[k] >= rl_curve[k]), None
        )
        out["families"][family] = {
            "n": len(records),
            "base_greedy_acc": round(sum(r["base_greedy"] for r in records) / len(records), 4),
            "rl_greedy_acc": round(sum(r["rl_greedy"] for r in records) / len(records), 4),
            "median_p_base": _median(p_base),
            "median_p_rl": _median(p_rl),
            "support_size_base": {
                "p>1e-3": sum(p > 1e-3 for p in p_base),
                f"p>{SUPPORT_EPS}": sum(p > SUPPORT_EPS for p in p_base),
            },
            "support_size_rl": {
                "p>1e-3": sum(p > 1e-3 for p in p_rl),
                f"p>{SUPPORT_EPS}": sum(p > SUPPORT_EPS for p in p_rl),
            },
            "pass_at_k_base": base_curve,
            "pass_at_k_rl": rl_curve,
            "base_catches_rl_at_k": crossover,
            "rl_solved": {
                "count": len(rl_solved),
                "min_p_base": rl_solved_p_base[0] if rl_solved_p_base else None,
                "median_p_base": _median(rl_solved_p_base) if rl_solved_p_base else None,
                "n_below_support_eps": len(expansion),
                "expansion_problems": expansion,
            },
            "lost_support_count": lost,
        }
    return out


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def plot_pass_at_k(per_seed: list[dict], outdir: Path) -> None:
    fig, axes = plt.subplots(1, 3, figsize=(14, 4.2), sharey=True)
    for ax, family in zip(axes, FAMILIES):
        for seed_summary in per_seed:
            fam = seed_summary["families"][family]
            ax.plot(KS, [fam["pass_at_k_base"][k] for k in KS], "o-", color="#1f77b4",
                    alpha=0.8, label=f"base (seed {seed_summary['seed']})")
            ax.plot(KS, [fam["pass_at_k_rl"][k] for k in KS], "s-", color="#d62728",
                    alpha=0.8, label=f"RLVR (seed {seed_summary['seed']})")
        ax.set_xscale("log", base=2)
        ax.set_title(family)
        ax.set_xlabel("k (samples, T=1.0)")
        ax.grid(alpha=0.3)
    axes[0].set_ylabel("pass@k (analytic)")
    handles, labels = axes[0].get_legend_handles_labels()
    seen, uniq_h, uniq_l = set(), [], []
    for h, l in zip(handles, labels):
        if l not in seen:
            seen.add(l)
            uniq_h.append(h)
            uniq_l.append(l)
    fig.legend(uniq_h, uniq_l, loc="lower center", ncol=4, frameon=False)
    fig.suptitle("pass@k before vs after RLVR, by problem family")
    fig.tight_layout(rect=(0, 0.08, 1, 1))
    fig.savefig(outdir / "pass_at_k.png", dpi=130)
    plt.close(fig)


def plot_support_scatter(all_metrics: list[dict], outdir: Path) -> None:
    colors = {"f1_two_digit": "#1f77b4", "f2_three_digit": "#ff7f0e", "f3_four_digit": "#2ca02c"}
    markers = {0: "o", 1: "^"}
    fig, ax = plt.subplots(figsize=(6.4, 6.0))
    for idx, metrics in enumerate(all_metrics):
        for record in metrics["eval"]["problems"]:
            x = max(math.exp(record["logp_base"]), FLOOR)
            y = max(math.exp(record["logp_rl"]), FLOOR)
            ax.scatter(x, y, s=9, alpha=0.45, marker=markers[idx % 2],
                       color=colors[record["family"]], linewidths=0)
    ax.plot([FLOOR, 1], [FLOOR, 1], "k--", linewidth=0.8, label="no change")
    ax.axvline(1e-6, color="gray", linewidth=0.7, linestyle=":")
    ax.axhline(1e-6, color="gray", linewidth=0.7, linestyle=":")
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlim(FLOOR, 2)
    ax.set_ylim(FLOOR, 2)
    ax.set_xlabel("P_base(correct answer)  [exact, floor 1e-12]")
    ax.set_ylabel("P_RLVR(correct answer)")
    handles = [plt.Line2D([], [], marker="o", linestyle="", color=c, label=f)
               for f, c in colors.items()]
    ax.legend(handles=handles, loc="upper left", fontsize=8)
    ax.set_title("Per-problem support: RLVR vs base (dotted lines: 1e-6 support threshold)")
    fig.tight_layout()
    fig.savefig(outdir / "support_scatter.png", dpi=130)
    plt.close(fig)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=Path("../results"))
    args = parser.parse_args()

    paths = sorted(args.results.glob("metrics_seed*.json"))
    if not paths:
        raise SystemExit(f"no metrics files in {args.results}")
    all_metrics = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    per_seed = [analyze_seed(m) for m in all_metrics]

    summary = {
        "inputs": [p.name for p in paths],
        "support_eps": SUPPORT_EPS,
        "ks": KS,
        "per_seed": per_seed,
    }
    out = args.results / "summary.json"
    out.write_text(json.dumps(summary, indent=1), encoding="utf-8")
    plot_pass_at_k(per_seed, args.results)
    plot_support_scatter(all_metrics, args.results)
    print(f"wrote {out}, pass_at_k.png, support_scatter.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

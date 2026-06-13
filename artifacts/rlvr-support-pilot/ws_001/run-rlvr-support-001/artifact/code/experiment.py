#!/usr/bin/env python3
"""RLVR support experiment: does RLVR sharpen base-model support or expand it?

Design
------
A small char-level decoder-only transformer is pretrained on integer addition
("a+b=" -> "sum\\n") with a skewed family mix:

- f1_two_digit:   both operands in [0, 99]            (dominant in pretraining)
- f2_three_digit: at least one operand in [100, 999]  (rare in pretraining)
- f3_four_digit:  at least one operand in [1000, 9999] (absent in pretraining)

The pretrained checkpoint is the "base model". A GRPO-style RLVR phase then
trains it with an exact-match verifiable reward on fresh problems drawn
uniformly from all three families (evaluation problems excluded).

Because every problem has exactly one correct answer string, support is
exactly measurable: P(correct | prompt) is computed by teacher forcing, and
pass@k at temperature 1.0 follows analytically as 1 - (1 - p)^k. The final
evaluation records, per problem, the base and RL log-probabilities of the
correct answer plus greedy-decoding correctness for both models.

Usage
-----
    python3 experiment.py --seed 17                  # full run
    python3 experiment.py --seed 17 --smoke          # quick pipeline check

Outputs metrics_seed<seed>.json into --outdir (default ../results).
"""

from __future__ import annotations

import argparse
import copy
import json
import random
import sys
import time
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F

VOCAB = "0123456789+=\n"
STOI = {ch: i for i, ch in enumerate(VOCAB)}
PAD = len(VOCAB)
VOCAB_SIZE = len(VOCAB) + 1
CTX = 24
NEWLINE = STOI["\n"]
FAMILIES = ("f1_two_digit", "f2_three_digit", "f3_four_digit")
EVAL_SEED = 1234  # fixed across seeds so every run scores the same problems


def encode(text: str) -> list[int]:
    return [STOI[ch] for ch in text]


def sample_operands(family: str, rng: random.Random) -> tuple[int, int]:
    if family == "f1_two_digit":
        return rng.randint(0, 99), rng.randint(0, 99)
    if family == "f2_three_digit":
        a, b = rng.randint(100, 999), rng.randint(0, 999)
    else:
        a, b = rng.randint(1000, 9999), rng.randint(0, 9999)
    return (a, b) if rng.random() < 0.5 else (b, a)


def make_example(a: int, b: int) -> tuple[str, str]:
    return f"{a}+{b}=", f"{a + b}\n"


class Block(nn.Module):
    def __init__(self, dim: int, heads: int) -> None:
        super().__init__()
        self.ln1 = nn.LayerNorm(dim)
        self.attn = nn.MultiheadAttention(dim, heads, batch_first=True)
        self.ln2 = nn.LayerNorm(dim)
        self.mlp = nn.Sequential(
            nn.Linear(dim, 4 * dim), nn.GELU(), nn.Linear(4 * dim, dim)
        )

    def forward(self, x: torch.Tensor, attn_mask: torch.Tensor) -> torch.Tensor:
        h = self.ln1(x)
        attended, _ = self.attn(h, h, h, attn_mask=attn_mask, need_weights=False)
        x = x + attended
        return x + self.mlp(self.ln2(x))


class TinyLM(nn.Module):
    def __init__(self, dim: int = 128, heads: int = 4, layers: int = 4) -> None:
        super().__init__()
        self.tok = nn.Embedding(VOCAB_SIZE, dim)
        self.pos = nn.Embedding(CTX, dim)
        self.blocks = nn.ModuleList(Block(dim, heads) for _ in range(layers))
        self.ln = nn.LayerNorm(dim)
        self.head = nn.Linear(dim, VOCAB_SIZE)
        mask = torch.triu(torch.full((CTX, CTX), float("-inf")), diagonal=1)
        self.register_buffer("causal", mask)

    def forward(self, idx: torch.Tensor) -> torch.Tensor:
        _, length = idx.shape
        x = self.tok(idx) + self.pos(torch.arange(length, device=idx.device))[None]
        attn_mask = self.causal[:length, :length]
        for block in self.blocks:
            x = block(x, attn_mask)
        return self.head(self.ln(x))


def make_tensors(examples: list[tuple[str, str]]):
    """Right-padded (input, target, answer-position mask) for next-token loss."""
    batch = len(examples)
    seq = torch.full((batch, CTX), PAD, dtype=torch.long)
    mask = torch.zeros((batch, CTX - 1), dtype=torch.float32)
    for i, (prompt, answer) in enumerate(examples):
        ids = encode(prompt + answer)
        seq[i, : len(ids)] = torch.tensor(ids, dtype=torch.long)
        mask[i, len(prompt) - 1 : len(ids) - 1] = 1.0
    return seq[:, :-1], seq[:, 1:], mask


def answer_logprobs(model: nn.Module, examples: list[tuple[str, str]]) -> torch.Tensor:
    """Sum of token log-probs over the answer span, per example (exact)."""
    inp, tgt, mask = make_tensors(examples)
    logits = model(inp)
    ce = F.cross_entropy(
        logits.reshape(-1, VOCAB_SIZE), tgt.reshape(-1), reduction="none"
    ).reshape(inp.shape[0], -1)
    return -(ce * mask).sum(dim=1)


@torch.no_grad()
def generate(
    model: nn.Module,
    prompts: list[str],
    max_new: int,
    temperature: float = 1.0,
    greedy: bool = False,
) -> list[str]:
    model.eval()
    batch = len(prompts)
    buf = torch.full((batch, CTX), PAD, dtype=torch.long)
    lengths = torch.zeros(batch, dtype=torch.long)
    for i, prompt in enumerate(prompts):
        ids = encode(prompt)
        buf[i, : len(ids)] = torch.tensor(ids, dtype=torch.long)
        lengths[i] = len(ids)
    done = torch.zeros(batch, dtype=torch.bool)
    rows = torch.arange(batch)
    for _ in range(max_new):
        logits = model(buf)
        step_logits = logits[rows, lengths - 1]
        step_logits[:, PAD] = float("-inf")
        if greedy:
            nxt = step_logits.argmax(dim=-1)
        else:
            nxt = torch.multinomial(
                F.softmax(step_logits / temperature, dim=-1), 1
            ).squeeze(-1)
        active = (~done) & (lengths < CTX - 1)
        buf[rows[active], lengths[active]] = nxt[active]
        done = done | (active & (nxt == NEWLINE))
        lengths = lengths + active.long()
        if bool(done.all()):
            break
    answers = []
    for i, prompt in enumerate(prompts):
        ids = buf[i, len(prompt) : int(lengths[i])].tolist()
        answers.append("".join(VOCAB[t] for t in ids if t < len(VOCAB)))
    return answers


@torch.no_grad()
def greedy_correct(model: nn.Module, problems: list[tuple[int, int]], max_new: int) -> list[int]:
    prompts = [make_example(a, b)[0] for a, b in problems]
    expected = [make_example(a, b)[1] for a, b in problems]
    answers = generate(model, prompts, max_new, greedy=True)
    return [int(answer == truth) for answer, truth in zip(answers, expected)]


def build_eval_sets(n_per_family: int) -> dict[str, list[tuple[int, int]]]:
    rng = random.Random(EVAL_SEED)
    sets: dict[str, list[tuple[int, int]]] = {}
    for family in FAMILIES:
        seen: set[tuple[int, int]] = set()
        problems: list[tuple[int, int]] = []
        while len(problems) < n_per_family:
            a, b = sample_operands(family, rng)
            if (a, b) in seen:
                continue
            seen.add((a, b))
            problems.append((a, b))
        sets[family] = problems
    return sets


def pretrain(model, cfg, data_rng, eval_keys, log) -> float:
    opt = torch.optim.AdamW(model.parameters(), lr=cfg["pretrain_lr"], weight_decay=0.01)
    weights = [1.0 - cfg["f2_pretrain_frac"], cfg["f2_pretrain_frac"], 0.0]
    model.train()
    loss = torch.tensor(0.0)
    for step in range(1, cfg["pretrain_steps"] + 1):
        examples = []
        while len(examples) < cfg["pretrain_batch"]:
            family = data_rng.choices(FAMILIES, weights=weights)[0]
            a, b = sample_operands(family, data_rng)
            if (a, b) in eval_keys:
                continue
            examples.append(make_example(a, b))
        inp, tgt, mask = make_tensors(examples)
        logits = model(inp)
        ce = F.cross_entropy(
            logits.reshape(-1, VOCAB_SIZE), tgt.reshape(-1), reduction="none"
        ).reshape(inp.shape[0], -1)
        loss = (ce * mask).sum() / mask.sum()
        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        if step == 1 or step % 250 == 0:
            log(f"pretrain step {step}/{cfg['pretrain_steps']} loss {loss.item():.4f}")
    return float(loss.item())


def rlvr(model, cfg, rl_rng, eval_keys, eval_sets, log):
    """GRPO-style RLVR: group-mean advantage, exact-match reward, no KL term."""
    opt = torch.optim.AdamW(model.parameters(), lr=cfg["rl_lr"], weight_decay=0.0)
    group, n_prompts = cfg["rl_group"], cfg["rl_prompts"]
    rl_families = cfg["rl_families"]
    reward_log, probe_log = [], []
    for step in range(1, cfg["rl_steps"] + 1):
        problems = []
        while len(problems) < n_prompts:
            family = rl_rng.choice(rl_families)
            a, b = sample_operands(family, rl_rng)
            if (a, b) in eval_keys:
                continue
            problems.append((family, a, b))
        prompts, expected = [], []
        for family, a, b in problems:
            prompt, answer = make_example(a, b)
            prompts += [prompt] * group
            expected += [answer] * group
        answers = generate(model, prompts, cfg["max_new"], temperature=cfg["rl_temperature"])
        rewards = torch.tensor(
            [1.0 if answer == truth else 0.0 for answer, truth in zip(answers, expected)]
        )
        adv = rewards.view(n_prompts, group)
        adv = (adv - adv.mean(dim=1, keepdim=True)).reshape(-1)
        model.train()
        logp = answer_logprobs(model, list(zip(prompts, answers)))
        loss = -(adv * logp).mean()
        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        reward_log.append(round(float(rewards.mean()), 4))
        if step % cfg["probe_every"] == 0:
            probe = {
                family: round(
                    sum(greedy_correct(model, eval_sets[family][:50], cfg["max_new"])) / 50, 3
                )
                for family in FAMILIES
            }
            probe_log.append({"step": step, "greedy_acc": probe})
            log(f"rl step {step}/{cfg['rl_steps']} mean_reward {reward_log[-1]:.3f} probe {probe}")
    return reward_log, probe_log


def evaluate(base_model, rl_model, eval_sets, max_new):
    records = []
    for family, problems in eval_sets.items():
        examples = [make_example(a, b) for a, b in problems]
        with torch.no_grad():
            logp_base = answer_logprobs(base_model, examples)
            logp_rl = answer_logprobs(rl_model, examples)
        base_g = greedy_correct(base_model, problems, max_new)
        rl_g = greedy_correct(rl_model, problems, max_new)
        for (a, b), lb, lr, bg, rg in zip(
            problems, logp_base.tolist(), logp_rl.tolist(), base_g, rl_g
        ):
            records.append(
                {
                    "family": family,
                    "a": a,
                    "b": b,
                    "logp_base": lb,
                    "logp_rl": lr,
                    "base_greedy": bg,
                    "rl_greedy": rg,
                }
            )
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--outdir", type=Path, default=Path("../results"))
    parser.add_argument("--f2-frac", type=float, default=0.005)
    parser.add_argument("--rl-lr", type=float, default=3e-5)
    parser.add_argument("--pretrain-steps", type=int, default=4000)
    parser.add_argument("--rl-steps", type=int, default=600)
    parser.add_argument("--rl-families", default=",".join(FAMILIES),
                        help="comma-separated families to draw RL training prompts from")
    parser.add_argument("--save-base", type=Path, default=None,
                        help="save the pretrained base state_dict to this path")
    parser.add_argument("--load-base", type=Path, default=None,
                        help="skip pretraining and load the base state_dict from this path")
    parser.add_argument("--smoke", action="store_true", help="tiny run to validate the pipeline")
    args = parser.parse_args()

    rl_families = tuple(
        entry.strip() for entry in args.rl_families.split(",") if entry.strip()
    )
    if not rl_families:
        raise SystemExit("--rl-families must name at least one family")
    unknown = [f for f in rl_families if f not in FAMILIES]
    if unknown:
        raise SystemExit(f"unknown --rl-families entries: {unknown}; valid: {FAMILIES}")

    cfg = {
        "dim": 128,
        "heads": 4,
        "layers": 4,
        "ctx": CTX,
        "pretrain_steps": 200 if args.smoke else args.pretrain_steps,
        "pretrain_batch": 256,
        "pretrain_lr": 3e-4,
        "f2_pretrain_frac": args.f2_frac,
        "f3_pretrain_frac": 0.0,
        "rl_steps": 20 if args.smoke else args.rl_steps,
        "rl_prompts": 24,
        "rl_group": 8,
        "rl_lr": args.rl_lr,
        "rl_temperature": 1.0,
        "rl_kl_coef": 0.0,  # R1-Zero-style RLVR: no KL penalty to the base policy
        "rl_families": list(rl_families),
        "max_new": 6,
        "probe_every": 5 if args.smoke else 100,
        "eval_per_family": 200,
        "eval_seed": EVAL_SEED,
        "seed": args.seed,
        "base_loaded_from_checkpoint": bool(args.load_base and args.load_base.exists()),
    }

    torch.set_num_threads(2)
    torch.manual_seed(args.seed)
    data_rng = random.Random(args.seed)
    rl_rng = random.Random(args.seed + 1)

    def log(message: str) -> None:
        print(f"[seed {args.seed}] {message}", flush=True)

    started = time.time()
    eval_sets = build_eval_sets(cfg["eval_per_family"])
    eval_keys = {pair for problems in eval_sets.values() for pair in problems}

    model = TinyLM(cfg["dim"], cfg["heads"], cfg["layers"])
    n_params = sum(p.numel() for p in model.parameters())
    log(f"model parameters: {n_params}")

    if cfg["base_loaded_from_checkpoint"]:
        model.load_state_dict(torch.load(args.load_base, map_location="cpu"))
        final_loss = None
        log(f"loaded base checkpoint from {args.load_base}")
    else:
        final_loss = pretrain(model, cfg, data_rng, eval_keys, log)
        if args.save_base:
            args.save_base.parent.mkdir(parents=True, exist_ok=True)
            torch.save(model.state_dict(), args.save_base)
            log(f"saved base checkpoint to {args.save_base}")
    base_model = copy.deepcopy(model)
    base_acc = {
        family: round(sum(greedy_correct(base_model, problems, cfg["max_new"])) / len(problems), 4)
        for family, problems in eval_sets.items()
    }
    log(f"base greedy accuracy: {base_acc}")

    reward_log, probe_log = rlvr(model, cfg, rl_rng, eval_keys, eval_sets, log)
    records = evaluate(base_model, model, eval_sets, cfg["max_new"])
    rl_acc = {
        family: round(
            sum(r["rl_greedy"] for r in records if r["family"] == family)
            / cfg["eval_per_family"],
            4,
        )
        for family in FAMILIES
    }
    log(f"rl greedy accuracy: {rl_acc}")

    metrics = {
        "seed": args.seed,
        "config": cfg,
        "n_params": n_params,
        "wall_seconds": round(time.time() - started, 1),
        "pretrain": {"final_loss": final_loss, "base_greedy_acc": base_acc},
        "rl": {"mean_reward_by_step": reward_log, "probe": probe_log, "rl_greedy_acc": rl_acc},
        "eval": {"problems": records},
    }
    args.outdir.mkdir(parents=True, exist_ok=True)
    out_path = args.outdir / f"metrics_seed{args.seed}.json"
    out_path.write_text(json.dumps(metrics, indent=1), encoding="utf-8")
    log(f"wrote {out_path} after {metrics['wall_seconds']}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
